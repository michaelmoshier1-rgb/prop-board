"""
NBA player prop projection model.

Pipeline per player:
  1. Minutes: recency-weighted minutes blended with season average, then
     - new absences (teammates ruled out who were playing recently) redistributed to the rotation,
     - back-to-back trim, blowout trim from the spread.
  2. Per-minute rates: Bayesian-shrunk toward last season (or position average), recency-weighted.
  3. Usage bump: stat volume freed up by new absences is redistributed, weighted to high-usage players.
  4. Context: market-implied team total (from spread + total) vs team baseline drives scoring;
     market pace + opponent allowed rates drive rebounds/assists/stocks/turnovers.
  5. Monte Carlo: rate uncertainty (gamma posterior + model-error floor) drawn per simulation,
     minutes ~ Normal, each stat ~ Negative Binomial given minutes with dispersion
     estimated from this season's data. Combos are summed per simulation so they inherit the
     shared-minutes correlation.
"""
import math
import zlib
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np

from . import config as C
from .util import norm_name

STATS = C.BASE_STATS


def pos_group(p):
    p = (p or "").upper()
    if p.startswith("C"):
        return "C"
    if p.startswith("F") or p in ("SF", "PF"):
        return "F"
    return "G"


def hl_weights(n, half_life):
    return 0.5 ** (np.arange(n) / half_life)


class Model:
    def __init__(self, logs, prior, asof):
        self.asof = asof
        logs = [r for r in logs if r.get("d") and r["d"] < asof]
        self.by_player = defaultdict(list)
        tg = {}
        team_dates = defaultdict(set)
        for r in logs:
            self.by_player[r["id"]].append(r)
            key = (r["g"], r["t"])
            if key not in tg:
                tg[key] = {"d": r["d"], "t": r["t"], "o": r["o"], **{s: 0.0 for s in STATS}}
            for s in STATS:
                tg[key][s] += r[s]
            team_dates[r["t"]].add((r["d"], r["g"]))
        for rows in self.by_player.values():
            rows.sort(key=lambda r: r["d"], reverse=True)  # most recent first
        self.tg = tg
        self.team_games = {t: sorted(v, reverse=True) for t, v in team_dates.items()}
        self.prior = {norm_name(k): v for k, v in (prior or {}).items()}

        # league per-team-game averages
        n = max(len(tg), 1)
        self.lg = {s: sum(v[s] for v in tg.values()) / n for s in STATS}
        if not tg:
            self.lg = {"pts": 114, "reb": 44, "ast": 26, "fg3m": 13, "blk": 5, "stl": 8, "tov": 14}

        # position per-minute rates
        pm = defaultdict(lambda: defaultdict(float))
        for r in logs:
            g = pos_group(r.get("pos"))
            pm[g]["min"] += r["min"]
            for s in STATS:
                pm[g][s] += r[s]
        default_pos = {"G": {"pts": .48, "reb": .13, "ast": .15, "fg3m": .075, "blk": .012, "stl": .033, "tov": .055},
                       "F": {"pts": .45, "reb": .20, "ast": .08, "fg3m": .055, "blk": .022, "stl": .028, "tov": .045},
                       "C": {"pts": .46, "reb": .31, "ast": .07, "fg3m": .02, "blk": .05, "stl": .025, "tov": .05}}
        self.pos_rate = {}
        for g in ("G", "F", "C"):
            if pm[g]["min"] > 3000:
                self.pos_rate[g] = {s: pm[g][s] / pm[g]["min"] for s in STATS}
            else:
                self.pos_rate[g] = default_pos[g]

        self.phi = self._estimate_phi()
        self._opp_cache = {}

    # ---------- dispersion ----------
    def _estimate_phi(self):
        phi = dict(C.DEFAULT_PHI)
        for s in STATS:
            num = den = 0.0
            for rows in self.by_player.values():
                rows15 = [r for r in rows if r["min"] >= 15]
                if len(rows15) < 8:
                    continue
                tm = sum(r["min"] for r in rows15)
                rate = sum(r[s] for r in rows15) / tm
                if rate <= 0:
                    continue
                for r in rows15:
                    e = rate * r["min"]
                    num += (r[s] - e) ** 2
                    den += e
            if den > 2000:  # enough volume to trust
                # small-sample rates overfit residuals, so inflate slightly
                phi[s] = float(min(max(num / den * 1.05, 1.0), 3.2))
        return phi

    # ---------- team context ----------
    def team_recent(self, team, stat, half_life=10, n=25):
        games = self.team_games.get(team, [])[:n]
        if not games:
            return self.lg[stat]
        vals = np.array([self.tg[(g, team)][stat] for _, g in games])
        w = hl_weights(len(vals), half_life)
        return float((vals * w).sum() / w.sum())

    def team_game_total(self, team):
        games = self.team_games.get(team, [])[:25]
        if not games:
            return self.lg["pts"] * 2
        vals = []
        for _, g in games:
            mine = self.tg[(g, team)]
            opp = self.tg.get((g, mine["o"]))
            vals.append(mine["pts"] + (opp["pts"] if opp else self.lg["pts"]))
        w = hl_weights(len(vals), 10)
        return float((np.array(vals) * w).sum() / w.sum())

    def opp_allowed(self, opp, stat):
        """How much opponents of `opp` produce in `stat`, relative to league, shrunk."""
        key = (opp, stat)
        if key in self._opp_cache:
            return self._opp_cache[key]
        vals = [v[stat] for (g, t), v in self.tg.items() if v["o"] == opp]
        if not vals or self.lg[stat] <= 0:
            f = 1.0
        else:
            raw = (sum(vals) / len(vals)) / self.lg[stat]
            n = len(vals)
            f = 1 + (raw - 1) * n / (n + 15)
        self._opp_cache[key] = f
        return f

    def played_yesterday(self, team, date):
        y = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        return any(d == y for d, _ in self.team_games.get(team, [])[:2])

    # ---------- player pieces ----------
    def base_minutes(self, rows):
        last = rows[:15]
        w = hl_weights(len(last), 5)
        recent = float((np.array([r["min"] for r in last]) * w).sum() / w.sum())
        season = float(np.mean([r["min"] for r in rows]))
        mu = 0.7 * recent + 0.3 * season
        if len(rows) < 4:
            pr = self.prior.get(norm_name(rows[0]["n"]))
            if pr and pr.get("gp", 0) >= 10:
                mpg = pr["min"] / pr["gp"]
                k = len(rows) / 4
                mu = k * mu + (1 - k) * mpg
        return mu

    def rates(self, rows):
        name = norm_name(rows[0]["n"])
        pos = pos_group(rows[0].get("pos"))
        pr = self.prior.get(name)
        w = hl_weights(len(rows), 12)
        w = w * len(rows) / w.sum()  # recency changes the mix, not the amount of evidence
        mins = np.array([r["min"] for r in rows])
        wm = float((w * mins).sum())
        out, unc = {}, {}
        for s in STATS:
            base = self.pos_rate[pos][s]
            k = C.PSEUDO_MIN[s]
            if pr and pr.get("min", 0) >= 300:
                prior_rate = (pr.get(s, 0) + 300 * base) / (pr["min"] + 300)
            else:
                # position averages say little about an individual player: weak prior
                prior_rate = base
                k *= 0.3
            x = float((w * np.array([r[s] for r in rows])).sum())
            alpha = k * prior_rate + x  # gamma posterior shape
            out[s] = alpha / (k + wm)
            # relative uncertainty of the rate itself + a floor for minutes/context model error
            unc[s] = math.sqrt(self.phi.get(s, 1.0) / max(alpha, 1e-6) + 0.07 ** 2)
        return out, unc

    def team_roster(self, team):
        """Players whose most recent game was for `team` and who've played in the team's last 10."""
        recent = self.team_games.get(team, [])
        recent10 = {g for _, g in recent[:10]}
        recent5 = [g for _, g in recent[:5]]
        recent3 = {g for _, g in recent[:3]}
        roster = []
        for pid, rows in self.by_player.items():
            if rows[0]["t"] != team:
                continue
            games = {r["g"] for r in rows}
            if not games & recent10:
                continue
            frac5 = sum(1 for g in recent5 if g in games) / max(len(recent5), 1)
            frac10 = sum(1 for _, g in recent[:10] if g in games) / max(min(len(recent), 10), 1)
            missed3 = len(recent3) == 3 and not (games & recent3)
            roster.append({"pid": pid, "rows": rows, "frac5": frac5, "frac10": frac10, "missed3": missed3})
        return roster

    # ---------- main projection ----------
    def project_team(self, team, opp, date, spread_team=None, total=None, injuries=None):
        """spread_team: this team's spread (negative = favored). Returns {norm_name: projection}."""
        injuries = injuries or {}
        roster = self.team_roster(team)
        active, out_new = [], []
        for p in roster:
            rows = p["rows"]
            nm = norm_name(rows[0]["n"])
            inj = injuries.get(nm, {}).get("status", "ok")
            mu = self.base_minutes(rows)
            r, unc = self.rates(rows)
            entry = {"unc": unc, "name": rows[0]["n"], "key": nm, "pid": p["pid"], "pos": rows[0].get("pos", ""),
                     "mu": mu, "rates": r, "status": inj, "gp": len(rows), "frac5": p["frac5"],
                     "starter": rows[0].get("s", 0), "avail": p["frac10"]}
            if inj == "out":
                if p["frac5"] > 0:
                    out_new.append(entry)
                continue
            if p["missed3"] and inj != "gtd":
                continue  # out of rotation or unlisted absence, already reflected in teammates' minutes
            active.append(entry)
        if not active:
            return {}

        # 1) redistribute minutes from newly-absent rotation players
        m_out = sum(e["mu"] * e["frac5"] for e in out_new if e["mu"] >= 8)
        rot = [e for e in active if e["mu"] >= 6]
        if m_out > 0 and rot:
            tot = sum(e["mu"] for e in rot)
            add = 0.9 * m_out
            for e in rot:
                cap = min(e["mu"] * 1.3, 40.0)
                e["mu"] = min(e["mu"] + add * e["mu"] / tot, max(cap, e["mu"]))
        # Team-minutes check uses EXPECTED minutes (minutes when he plays x how often he's played lately),
        # so fringe players who only appear in some games don't squeeze the starters.
        s = sum(e["mu"] * max(e["avail"], 0.2) for e in active)
        if s > 242:
            for e in active:
                e["mu"] *= 242 / s

        # 2) back-to-back + blowout risk
        b2b = self.played_yesterday(team, date)
        for e in active:
            if b2b and e["mu"] > 28:
                e["mu"] *= 0.97
            if spread_team is not None and abs(spread_team) > 7 and e["mu"] >= 28:
                e["mu"] *= 1 - 0.006 * (abs(spread_team) - 7)

        # 3) usage bump from newly-absent volume
        bumps = {}
        for s_, beta in (("pts", 0.30), ("fg3m", 0.30), ("ast", 0.25), ("reb", 0.20), ("tov", 0.25)):
            missing = sum(e["rates"][s_] * e["mu"] * e["frac5"] for e in out_new)
            team_base = max(self.team_recent(team, s_), 1e-6)
            share = missing / team_base
            if share <= 0:
                continue
            avg_rate = np.mean([e["rates"][s_] for e in rot]) if rot else 0
            for e in active:
                rel = (e["rates"][s_] / avg_rate) if avg_rate > 0 else 1
                b = 1 + beta * share * min(rel, 2.0)
                bumps.setdefault(e["key"], {})[s_] = min(b, 1.25)

        # 4) market / opponent context
        mult = {s_: 1.0 for s_ in STATS}
        base_total = (self.team_game_total(team) + self.team_game_total(opp)) / 2
        if total and spread_team is not None:
            implied = total / 2 - spread_team / 2
            t_base = self.team_recent(team, "pts")
            ratio = min(max(implied / t_base, 0.85), 1.15) if t_base > 0 else 1
            pace = min(max(total / base_total, 0.9), 1.1) if base_total > 0 else 1
            mult["pts"] = ratio ** 0.8
            mult["fg3m"] = ratio ** 0.8 * self.opp_allowed(opp, "fg3m") ** 0.5
            mult["ast"] = ratio ** 0.7 * self.opp_allowed(opp, "ast") ** 0.5
        else:
            pace = 1.0
            mult["pts"] = self.opp_allowed(opp, "pts") ** 0.7
            mult["fg3m"] = self.opp_allowed(opp, "fg3m") ** 0.6
            mult["ast"] = self.opp_allowed(opp, "ast") ** 0.6
        for s_ in ("reb", "blk", "stl", "tov"):
            mult[s_] = pace ** 0.6 * self.opp_allowed(opp, s_) ** 0.6
        if b2b:
            mult["pts"] *= 0.99

        out = {}
        for e in active:
            r = {s_: e["rates"][s_] * mult[s_] * bumps.get(e["key"], {}).get(s_, 1.0) for s_ in STATS}
            # game-to-game minutes noise + uncertainty in the minutes estimate itself
            sd = math.hypot(max(3.0, 0.12 * e["mu"]), 1.5 + (4.0 / math.sqrt(e["gp"]))) + (2.5 if e["status"] == "gtd" else 0)
            out[e["key"]] = {
                "name": e["name"], "pid": e["pid"], "team": team, "opp": opp, "status": e["status"],
                "mu_min": round(e["mu"], 1), "sd_min": round(sd, 1), "rates": r, "unc": e["unc"],
                "mean": {s_: r[s_] * e["mu"] for s_ in STATS}, "gp": e["gp"],
                "context": {"b2b": b2b, "pace": round(pace, 3), "new_out": [o["name"] for o in out_new]},
            }
        return out

    # ---------- simulation ----------
    def simulate(self, proj, n=None, seed=None):
        n = n or C.N_SIMS
        rng = np.random.default_rng(seed if seed is not None else zlib.crc32(str(proj["pid"]).encode()))
        m = np.clip(rng.normal(proj["mu_min"], proj["sd_min"], n), 0, 48)
        draws = {}
        for s in STATS:
            sig = proj.get("unc", {}).get(s, 0.0)
            lam = proj["rates"][s] * m * np.exp(rng.normal(-sig * sig / 2, sig, n))
            phi = self.phi.get(s, 1.0)
            if phi > 1.02:
                shape = np.maximum(lam / (phi - 1), 1e-9)
                g = rng.gamma(shape, phi - 1)
                draws[s] = rng.poisson(g)
            else:
                draws[s] = rng.poisson(lam)
        return draws


def market_draws(draws, market_key):
    comps = C.MARKET_BY_KEY[market_key][3]
    x = draws[comps[0]].astype(np.int32).copy()
    for c in comps[1:]:
        x += draws[c]
    return x


def line_probs(x, line):
    """P(over), P(under), P(push) for a line."""
    over = float((x > line).mean())
    under = float((x < line).mean())
    return over, under, max(0.0, 1 - over - under)


def fair_line(x):
    """Half-point line where P(over) is closest to 50%."""
    med = float(np.median(x))
    cands = [math.floor(med) - 0.5 + i for i in range(0, 3)]
    return min(cands, key=lambda L: abs((x > L).mean() - 0.5))
