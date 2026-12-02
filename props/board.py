"""Price every prop on the slate against the model."""
from . import config as C
from .model import fair_line, line_probs, market_draws
from .util import am_to_dec, am_to_prob, devig, inv_logit, logit, nickname, norm_name

LADDER = [-3, -2, -1.5, -1, -0.5, 0, 0.5, 1, 1.5, 2, 3]


def match_games(espn_games, sgo_events):
    """Attach SGO events to ESPN games by team nicknames."""
    idx = {(nickname(g["home_name"]), nickname(g["away_name"])): g for g in espn_games}
    out = []
    for ev in sgo_events:
        g = idx.get((nickname(ev.get("home_name")), nickname(ev.get("away_name"))))
        if g:
            out.append((g, ev))
    return out


def find_proj(projs, name, team, opp):
    nm = norm_name(name)
    for t in (team, opp):
        p = projs.get(t, {}).get(nm)
        if p:
            return p
    parts = nm.split(" ")
    if len(parts) >= 2:  # last name + first initial within the two teams
        for t in (team, opp):
            for k, p in projs.get(t, {}).items():
                kp = k.split(" ")
                if len(kp) >= 2 and kp[-1] == parts[-1] and kp[0][0] == parts[0][0]:
                    return p
    return None


def price_rows(model, espn_games, snapshot, injuries, date, weights=None):
    """Returns (rows, projections_by_team, game_info). weights: market key -> model weight."""
    weights = weights or {}
    pairs = match_games(espn_games, snapshot.get("events", []))
    projs, games_out, rows = {}, [], []
    sim_cache = {}
    pend = []
    for g, ev in pairs:
        spread, total = ev.get("spread"), ev.get("total")
        if spread is None and g.get("espn_spread") is not None:
            spread = float(g["espn_spread"])
        if total is None and g.get("espn_total") is not None:
            total = float(g["espn_total"])
        home, away = g["home"], g["away"]
        projs[home] = model.project_team(home, away, date, spread, total, injuries)
        projs[away] = model.project_team(away, home, date, -spread if spread is not None else None,
                                         total, injuries)
        games_out.append({"id": g["espn_id"], "sgo_id": ev.get("sgo_id"), "home": home, "away": away,
                          "home_name": g["home_name"], "away_name": g["away_name"],
                          "start_et": g["start_et"], "state": g["state"], "detail": g.get("detail"),
                          "home_score": g.get("home_score"), "away_score": g.get("away_score"),
                          "spread": spread, "total": total})
        for pr in ev.get("props", []):
            team = home if pr.get("team_side") == "home" else away if pr.get("team_side") == "away" else None
            opp = away if team == home else home
            p = find_proj(projs, pr["name"], team or home, opp if team else away)
            if not p:
                continue
            team, opp = p["team"], p["opp"]
            key = p["pid"]
            if key not in sim_cache:
                sim_cache[key] = model.simulate(p)
            x = market_draws(sim_cache[key], pr["market"])
            line = pr["line"]
            po, pu, push = line_probs(x, line)
            dec_total = po + pu
            if dec_total <= 0:
                continue
            raw_over = min(max(po / dec_total, 0.005), 0.995)
            # market probability at this line: cross-book consensus if it's at the same line, else this book's
            # own two prices de-vigged. No market number -> no bet (raw model alone is too noisy to trust).
            q = None
            if pr.get("fair_over") and pr.get("fair_under") and pr.get("fair_line") == line:
                q, _ = devig(am_to_prob(pr["fair_over"]), am_to_prob(pr["fair_under"]))
            elif pr.get("over") is not None and pr.get("under") is not None:
                q, _ = devig(am_to_prob(pr["over"]), am_to_prob(pr["under"]))
            if not q:
                continue
            pend.append({"g": g, "ev": ev, "pr": pr, "p": p, "team": team, "opp": opp, "x": x, "line": line,
                         "raw": raw_over, "q": min(max(q, 0.005), 0.995), "push": push})

    # Market-centering: remove the model's typical gap to the market for each prop type on this slate
    # (median, in log-odds), so only player-specific disagreement is left to bet on.
    gaps = {}
    for it in pend:
        gaps.setdefault(it["pr"]["market"], []).append(logit(it["raw"]) - logit(it["q"]))
    bias = {m: (sorted(v)[len(v) // 2] if len(v) >= C.BIAS_MIN_PROPS else 0.0) for m, v in gaps.items()}

    for it in pend:
        g, ev, pr, p, x, line, q = it["g"], it["ev"], it["pr"], it["p"], it["x"], it["line"], it["q"]
        mk = pr["market"]
        wm = weights.get(mk, C.MODEL_WEIGHT)
        adj_over = inv_logit(logit(it["raw"]) - bias.get(mk, 0.0))
        blend_over = inv_logit(wm * logit(adj_over) + (1 - wm) * logit(q))
        sides = []
        for side, price, pw in (("over", pr.get("over"), blend_over), ("under", pr.get("under"), 1 - blend_over)):
            if price is None:
                continue
            be = am_to_prob(price)
            ev_ = pw * (am_to_dec(price) - 1) - (1 - pw)
            sides.append({"side": side, "price": price, "p": pw, "be": be, "edge": pw - be, "ev": ev_})
        if not sides:
            continue
        best = max(sides, key=lambda s: s["edge"])
        in_range = C.MIN_ODDS <= best["price"] <= C.MAX_ODDS
        ladder = {}
        for d in LADDER:
            o, u, _ = line_probs(x, line + d)
            ladder[str(d)] = round(o / (o + u), 4) if (o + u) > 0 else None
        comps = C.MARKET_BY_KEY[mk][3]
        mean = sum(p["mean"][c] for c in comps)
        rows.append({
            "game": g["espn_id"], "sgo_id": ev.get("sgo_id"), "start_et": g["start_et"],
            "game_state": g["state"], "sgo_player": pr["sgo_player"],
            "player": p["name"], "team": it["team"], "opp": it["opp"], "status": p["status"],
            "market": mk, "book": pr["book"], "line": line,
            "over": pr.get("over"), "under": pr.get("under"),
            "proj": round(mean, 1), "fair_line": fair_line(x), "mu_min": p["mu_min"],
            "p_over": round(blend_over, 4), "p_over_model": round(adj_over, 4), "p_over_raw": round(it["raw"], 4),
            "bias": round(bias.get(mk, 0.0), 3), "p_over_mkt": round(q, 4), "w_model": wm,
            "push": round(it["push"], 3),
            "side": best["side"], "price": best["price"], "edge": round(best["edge"], 4),
            "ev": round(best["ev"], 4), "p_side": round(best["p"], 4),
            "gold": bool(best["edge"] >= C.edge_needed(best["side"]) and in_range),
            "ladder": ladder, "new_out": p["context"]["new_out"],
        })
    rows.sort(key=lambda r: -r["edge"])
    return rows, projs, games_out
