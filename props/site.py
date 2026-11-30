"""Writes docs/data.json for the static page."""
import glob
import os

from . import config as C
from .bets import CLOSE_DIR, GRADE_DIR, LOCK_DIR
from .util import load, save


def collect_results():
    all_bets = []
    for path in sorted(glob.glob(os.path.join(LOCK_DIR, "*.json"))):
        lock = load(path) or {}
        date = lock.get("date")
        closes = load(os.path.join(CLOSE_DIR, f"{date}.json"), {})
        grades = load(os.path.join(GRADE_DIR, f"{date}.json"), {})
        for b in lock.get("bets", []):
            row = {k: v for k, v in b.items() if k != "ladder"}
            row["locked_at"] = lock.get("locked_at")
            row.update(closes.get(b["id"], {}))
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


def build_results():
    bl = collect_results()
    bl.sort(key=lambda b: (b["date"], b.get("start_et") or "", b["player"]))
    by_market = []
    for key, label, _, _ in C.MARKETS:
        sub = [b for b in bl if b["market"] == key]
        if sub:
            by_market.append({"key": key, "label": label, **summarize(sub)})
    series, cu, ce = [], 0.0, 0.0
    for b in bl:
        if b["result"] in ("win", "loss", "push"):
            cu += b.get("profit", 0)
            ce += b.get("clv_ev", 0) or 0
            series.append({"date": b["date"], "player": b["player"], "units": round(cu, 3),
                           "exp": round(ce, 3)})
    clv_bars = [{"date": b["date"], "player": b["player"], "market": b["market"], "side": b["side"],
                 "line": b["line"], "close_line": b.get("close_line"), "clv": b["clv"],
                 "result": b["result"]} for b in bl if b.get("clv") is not None]
    cal = []
    for lo in (0.50, 0.55, 0.60, 0.65, 0.70):
        hi = lo + 0.05 if lo < 0.70 else 1.01
        sub = [b for b in bl if b["result"] in ("win", "loss") and lo <= b["p_model"] < hi]
        if sub:
            cal.append({"bucket": f"{int(lo*100)}–{int(min(hi,1)*100)}%" if lo < 0.70 else "70%+",
                        "n": len(sub), "pred": round(sum(b["p_model"] for b in sub) / len(sub), 3),
                        "hit": round(sum(b["result"] == "win" for b in sub) / len(sub), 3)})
    days = {}
    for b in bl:
        days.setdefault(b["date"], []).append(b)
    day_list = [{"date": d, **summarize(v), "bets": v} for d, v in sorted(days.items(), reverse=True)]
    return {"summary": summarize(bl), "by_market": by_market, "series": series,
            "clv_bars": clv_bars, "calibration": cal, "days": day_list}


def build(now, slate, espn_games, snapshot, rows, games, injuries, state):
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
        "lock_hour": C.LOCK_HOUR, "threshold": C.EDGE_THRESHOLD,
        "objects_30d": state.get("objects_30d"), "object_budget": C.OBJECT_BUDGET,
        "markets": [{"key": m[0], "label": m[1]} for m in C.MARKETS],
        "games": games, "board": board, "results": build_results(),
    }
    save(os.path.join(C.DOCS, "data.json"), out, compact=True)
