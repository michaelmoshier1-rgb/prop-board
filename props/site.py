"""Writes docs/data.json for the static page."""
import glob
import math
import os

from . import config as C
from .bets import CLOSE_DIR, GRADE_DIR, LIVE_DIR, LOCK_DIR, clv_intraday, compute_clv
from datetime import timedelta

from .util import load, save, to_et


def _logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def _min_odds(be):
    """Shortest American price whose break-even is <= be (anything at or better than it still clears the edge)."""
    if be >= 0.5:
        return math.ceil(-100 * be / (1 - be))
    return math.ceil(100 * (1 - be) / be)


def worst_ok(b):
    """Worst line/price still worth taking: our side's win prob, moved to other lines with the model's ladder,
    minus the edge cutoff = highest break-even we accept. Lines 0, 1 and 2 points worse than the placed line."""
    lad, p = b.get("ladder") or {}, b.get("p_model")
    if p is None or "0" not in lad or lad["0"] is None:
        return []
    sign = 1 if b["side"] == "over" else -1           # worse line: higher for overs, lower for unders
    side_p = lambda q: q if b["side"] == "over" else 1 - q
    out = []
    for step in (0, 1, 2):
        q = lad.get(str(step * sign) if step else "0")
        if q is None:
            continue
        p_new = 1 / (1 + math.exp(-(_logit(p) + _logit(side_p(q)) - _logit(side_p(lad["0"])))))
        be = p_new - C.edge_needed(b["side"])
        if be <= 0.01:
            break
        odds = max(_min_odds(be), C.MIN_ODDS)
        if odds > C.MAX_ODDS:
            break
        out.append({"line": b["line"] + step * sign, "odds": odds})
    return out


def collect_results():
    all_bets = []
    for path in sorted(glob.glob(os.path.join(LOCK_DIR, "*.json"))):
        lock = load(path) or {}
        date = lock.get("date")
        if not date or date < C.RESULTS_SINCE:
            continue
        closes = load(os.path.join(CLOSE_DIR, f"{date}.json"), {})
        grades = load(os.path.join(GRADE_DIR, f"{date}.json"), {})
        live = load(os.path.join(LIVE_DIR, f"{date}.json"), {})
        for b in lock.get("bets", []):
            row = {k: v for k, v in b.items() if k != "ladder"}
            row["worst_ok"] = worst_ok(b)
            row["locked_at"] = b.get("locked_at") or lock.get("locked_at")
            row["faded"] = bool(lock.get("fade"))   # bets from the old fade-mode days
            row.update(closes.get(b["id"], {}))
            lv = live.get(b["id"])
            row["clv_early"] = clv_early(b, lv)
            if lv and b["id"] not in closes:   # display only, kept apart from the official close/CLV
                c = compute_clv(b, dict(lv, source="live"))
                if c:
                    row["live"] = {"line": c["close_line"], "over": c["close_over"], "under": c["close_under"],
                                   "clv": c["clv"], "at": lv.get("at")}
            row.update(grades.get(b["id"], {}))
            row["result"] = grades.get(b["id"], {}).get("result", "pending")
            all_bets.append(row)
    return all_bets


def summarize(bl):
    graded = [b for b in bl if b["result"] in ("win", "loss", "push")]
    w = sum(b["result"] == "win" for b in graded)
    l = sum(b["result"] == "loss" for b in graded)
    p = sum(b["result"] == "push" for b in graded)
    units = sum(b.get("profit", 0) for b in graded)
    risked = sum(b["units"] for b in graded if b["result"] != "push")
    clvs = [b["clv"] for b in bl if b.get("clv") is not None]
    moves = [b["line_move"] for b in bl if b.get("line_move") is not None]
    return {
        "bets": len(bl), "graded": len(graded), "w": w, "l": l, "p": p,
        "void": sum(b["result"] == "void" for b in bl),
        "pending": sum(b["result"] == "pending" for b in bl),
        "units": round(units, 2), "roi": round(units / risked, 4) if risked else None,
        "avg_clv": round(sum(clvs) / len(clvs), 4) if clvs else None,
        "beat_close": round(sum(c > 0 for c in clvs) / len(clvs), 4) if clvs else None,
        "clv_n": len(clvs),
        "avg_line_move": round(sum(moves) / len(moves), 2) if moves else None,
        "exp_units": round(sum(b.get("clv_ev", 0) for b in graded if b.get("clv_ev") is not None), 2),
    }


def _graded_at(b):
    if b.get("graded_at"):
        return b["graded_at"]
    st = to_et(b.get("start_et"))
    return (st + timedelta(hours=C.GAME_HOURS)).isoformat(timespec="minutes") if st else None


def clv_early(b, lv):
    """CLV of the last price pulled before EARLY_CUTOFF_HOUR on game day (the 'early' part of the move)."""
    hist = (lv or {}).get("hist") or []
    cut = f"{b['date']}T{C.EARLY_CUTOFF_HOUR:02d}:00"
    pts = [h for h in hist if h.get("at") and h["at"][:16] < cut and h["at"][:10] == b["date"]]
    if not pts:
        return None
    c = compute_clv(b, dict(pts[-1], source="early"))
    return c["clv"] if c else None


def clv_timing(bl):
    """Average CLV built up early (placed -> ~5pm) vs late (~5pm -> close), on closed bets with both."""
    x = [b for b in bl if b.get("clv") is not None and b.get("clv_early") is not None]
    if not x:
        return None
    e = sum(b["clv_early"] for b in x) / len(x)
    t = sum(b["clv"] for b in x) / len(x)
    return {"n": len(x), "early": round(e, 4), "late": round(t - e, 4), "total": round(t, 4)}


MIN_CONF_GAMES = 15


def edge_confidence(bets):
    """P(true long-term no-vig CLV > 0) from closed bets. Bets in the same game move together, so the
    standard error is clustered by game (more honest than treating every prop as independent)."""
    x = [b for b in bets if b.get("clv") is not None]
    n = len(x)
    if n < 2:
        return None
    m = sum(b["clv"] for b in x) / n
    groups = {}
    for b in x:
        groups.setdefault((b["date"], str(b.get("game") or b.get("sgo_id"))), []).append(b["clv"] - m)
    G = len(groups)
    if G < MIN_CONF_GAMES:   # with only a handful of games the error estimate itself is unreliable
        return None
    var = sum(sum(g) ** 2 for g in groups.values()) / n ** 2 * G / (G - 1)
    if var <= 0:
        return None
    z = m / math.sqrt(var)
    out = {"p": round(0.5 * (1 + math.erf(z / math.sqrt(2))), 4), "n": n, "games": G, "m": round(m, 4)}
    ev = [b for b in x if b.get("clv_ev") is not None]
    if len(ev) >= 2:   # expected ROI per 1u at the no-vig close, same game clustering for its uncertainty
        r = sum(b["clv_ev"] for b in ev) / len(ev)
        gr = {}
        for b in ev:
            gr.setdefault((b["date"], str(b.get("game") or b.get("sgo_id"))), []).append(b["clv_ev"] - r)
        rv = sum(sum(g) ** 2 for g in gr.values()) / len(ev) ** 2 * len(gr) / max(len(gr) - 1, 1)
        out.update(roi=round(r, 4), roi_se=round(math.sqrt(rv), 4))
    return out


def projection(bl, slate, days=30):
    """Expected units over the next `days`: expected ROI (from no-vig CLV) x usual bets per day x 1u."""
    pt = edge_confidence(bl)
    recent = sorted({b["date"] for b in bl})[-7:]
    if not pt or "roi" not in pt or not recent:
        return None
    bpd = sum(1 for b in bl if b["date"] in recent) / len(recent)
    return {"roi": pt["roi"], "roi_se": pt["roi_se"], "bets_per_day": round(bpd, 1), "days": days, "unit": C.UNIT}


def confidence_series(bl, now):
    """One point per model run (only when it changes), backfilled by day the first time."""
    path = os.path.join(C.DATA, "confidence.json")
    hist = load(path, None)
    if hist is None:
        hist = []
        for d in sorted({b["date"] for b in bl if b.get("clv") is not None}):
            pt = edge_confidence([b for b in bl if b["date"] <= d])
            if pt:
                hist.append(dict(pt, t=f"{d}T23:59"))
    pt = edge_confidence(bl)
    if pt and (not hist or (hist[-1]["p"], hist[-1]["n"]) != (pt["p"], pt["n"])):
        hist.append(dict(pt, t=now.isoformat(timespec="minutes")))
    save(path, hist, compact=True)
    return hist


def build_results(slate):
    bl = collect_results()
    bl.sort(key=lambda b: (b["date"], b.get("start_et") or "", b["player"]))
    by_market = []
    for key, label, _, _ in C.MARKETS:
        sub = [b for b in bl if b["market"] == key]
        if sub:
            td = [b for b in sub if b["date"] == slate]
            by_market.append({"key": key, "label": label, **summarize(sub), "today": summarize(td)})
    graded = [b for b in bl if b["result"] in ("win", "loss", "push")]
    for b in graded:
        b["graded_at"] = _graded_at(b)
    events = [{"t": b["graded_at"], "u": round(b.get("profit", 0), 4), "r": 0 if b["result"] == "push" else b["units"]}
              for b in sorted(graded, key=lambda b: b["graded_at"] or "") if b["graded_at"]]
    clv_bars = [{"date": b["date"], "player": b["player"], "market": b["market"], "side": b["side"],
                 "line": b["line"], "close_line": b.get("close_line"), "clv": b["clv"],
                 "result": b["result"]} for b in bl if b.get("clv") is not None]
    days = {}
    for b in bl:
        days.setdefault(b["date"], []).append(b)
    day_list = [{"date": d, **summarize(v), "bets": v} for d, v in sorted(days.items(), reverse=True)]
    return {"summary": summarize(bl), "today": summarize([b for b in bl if b["date"] == slate]),
            "by_market": by_market, "events": events,
            "first_lock": min((b.get("locked_at") or b["date"] for b in bl), default=None),
            "clv_bars": clv_bars, "days": day_list}


def build(now, slate, espn_games, snapshot, rows, games, injuries, state, cal=None, W=None):
    lock = load(os.path.join(LOCK_DIR, f"{slate}.json"))
    lock_ids = {}
    if lock:
        grades = load(os.path.join(GRADE_DIR, f"{slate}.json"), {})
        for b in lock["bets"]:
            lock_ids[(b["sgo_player"], b["market"])] = {
                "side": b["side"], "line": b["line"], "price": b["price"],
                "result": grades.get(b["id"], {}).get("result", "pending")}
    board = {m[0]: [] for m in C.MARKETS}
    for r in rows:
        rr = {k: v for k, v in r.items() if k != "ladder"}
        rr["lock"] = lock_ids.get((r["sgo_player"], r["market"]))
        board[r["market"]].append(rr)
    if not games:  # no lines yet: still list the slate
        games = [{"id": g["espn_id"], "home": g["home"], "away": g["away"], "home_name": g["home_name"],
                  "away_name": g["away_name"], "start_et": g["start_et"], "state": g["state"],
                  "detail": g.get("detail"), "home_score": g.get("home_score"),
                  "away_score": g.get("away_score"), "spread": None, "total": None} for g in espn_games]
    out = {
        "updated": now.isoformat(), "slate": slate,
        "lines_as_of": (snapshot or {}).get("fetched_at"),
        "locked_at": lock.get("locked_at") if lock else None,
        "scan_hours": {"night": C.NIGHT_SCAN_HOUR, "day": C.DAY_SCAN_HOURS}, "threshold": C.EDGE_THRESHOLD, "over_extra": C.OVER_EXTRA_EDGE, "min_odds": C.MIN_ODDS,
        "calib": [{"key": m[0], "label": m[1], **((cal or {}).get(m[0]) or {}),
                   "w": (W or {}).get(m[0], (C.MODEL_WEIGHT, "default"))[0],
                   "w_src": (W or {}).get(m[0], (C.MODEL_WEIGHT, "default"))[1]} for m in C.MARKETS],
        "calib_min": C.CALIB_MIN,
        "objects_30d": state.get("objects_30d"), "object_budget": C.OBJECT_BUDGET,
        "markets": [{"key": m[0], "label": m[1]} for m in C.MARKETS],
        "games": games, "board": board, "results": dict(build_results(slate), clv_today=clv_intraday(slate, now),
                                                    confidence=confidence_series(collect_results(), now),
                                                    projection=projection(collect_results(), slate),
                                                    timing=clv_timing(collect_results())),
    }
    save(os.path.join(C.DOCS, "data.json"), out, compact=True)
