"""Locking, closing-line capture, CLV and grading. Lock files are write-once; grades are write-once."""
import os

from . import config as C
from .util import am_to_dec, am_to_prob, devig, load, norm_name, save

LOCK_DIR = os.path.join(C.DATA, "locks")
CLOSE_DIR = os.path.join(C.DATA, "closes")
GRADE_DIR = os.path.join(C.DATA, "grades")


def lock_path(date):
    return os.path.join(LOCK_DIR, f"{date}.json")


def is_locked(date):
    return os.path.exists(lock_path(date))


def archive_stale_lock(date, now_et):
    """Older-model lock + no game started yet -> archive it so today re-locks. Returns True if archived."""
    from .util import to_et
    path = lock_path(date)
    lock = load(path)
    if not lock or lock.get("model_version", 1) >= C.MODEL_VERSION:
        return False
    for b in lock.get("bets", []):
        st = to_et(b.get("start_et"))
        if st and st <= now_et:
            return False
    os.makedirs(os.path.join(C.DATA, "locks_archive"), exist_ok=True)
    os.replace(path, os.path.join(C.DATA, "locks_archive", f"{date}-v{lock.get('model_version', 1)}.json"))
    return True


def select_plays(rows, now_et):
    from .util import to_et
    picks, per_player = [], {}
    for r in sorted(rows, key=lambda r: -r["edge"]):
        if not r["gold"]:
            continue
        if C.SKIP_GTD and r["status"] == "gtd":
            continue
        st = to_et(r["start_et"])
        if r["game_state"] != "pre" or (st and st <= now_et):
            continue
        n = per_player.get(r["sgo_player"], 0)
        if n >= C.MAX_PLAYS_PER_PLAYER:
            continue
        per_player[r["sgo_player"]] = n + 1
        picks.append(r)
    return picks


def write_locks(date, rows, now_et):
    """Write-once. Returns the bets (existing file wins)."""
    path = lock_path(date)
    existing = load(path)
    if existing is not None:
        return existing["bets"]
    bets = []
    for r in select_plays(rows, now_et):
        bets.append({
            "id": f"{date}|{r['sgo_player']}|{r['market']}",
            "date": date, "game": r["game"], "sgo_id": r["sgo_id"], "start_et": r["start_et"],
            "sgo_player": r["sgo_player"], "player": r["player"], "team": r["team"], "opp": r["opp"],
            "market": r["market"], "side": r["side"], "line": r["line"], "price": r["price"],
            "book": r["book"], "p_model": r["p_side"], "edge": r["edge"], "ev": r["ev"],
            "proj": r["proj"], "fair_line": r["fair_line"], "ladder": r["ladder"],
            "units": C.UNIT,
        })
    save(path, {"date": date, "locked_at": now_et.isoformat(), "edge_threshold": C.EDGE_THRESHOLD,
                "model_version": C.MODEL_VERSION,
                "bets": bets})
    return bets


def _ladder_over(ladder, d):
    """Model P(over) at lock_line + d, nearest ladder point."""
    pts = [(float(k), v) for k, v in ladder.items() if v is not None]
    if not pts:
        return None
    return min(pts, key=lambda kv: abs(kv[0] - d))[1]


def compute_clv(bet, close):
    """close: {line, over, under, source}. CLV = fair close prob of our side (moved to our line) - our break-even."""
    line_c, co, cu = close.get("line"), close.get("over"), close.get("under")
    if line_c is None:
        return None
    if co is not None and cu is not None:
        q_over, _ = devig(am_to_prob(co), am_to_prob(cu))
    elif co is not None:
        q_over = am_to_prob(co) / 1.045
    elif cu is not None:
        q_over = 1 - am_to_prob(cu) / 1.045
    else:
        return None
    d = line_c - bet["line"]
    if d != 0:
        p_lock = _ladder_over(bet["ladder"], 0)
        p_close = _ladder_over(bet["ladder"], d)
        if p_lock is not None and p_close is not None:
            q_over = q_over + (p_lock - p_close)
    q_over = min(max(q_over, 0.01), 0.99)
    q = q_over if bet["side"] == "over" else 1 - q_over
    be = am_to_prob(bet["price"])
    line_move = (line_c - bet["line"]) if bet["side"] == "over" else (bet["line"] - line_c)
    return {
        "close_line": line_c, "close_over": co, "close_under": cu, "source": close.get("source"),
        "q_close": round(q, 4), "clv": round(q - be, 4),
        "clv_ev": round(q * (am_to_dec(bet["price"]) - 1) - (1 - q), 4),
        "line_move": line_move,
    }


def record_closes(date, bets, props_by_key, source, override=False):
    """props_by_key: (sgo_player, market) -> prop dict from a fresh SGO fetch."""
    path = os.path.join(CLOSE_DIR, f"{date}.json")
    closes = load(path, {})
    changed = False
    for b in bets:
        if b["id"] in closes and not override:
            continue
        if b["id"] in closes and closes[b["id"]].get("source") == "book_close":
            continue
        pr = props_by_key.get((b["sgo_player"], b["market"]))
        if not pr:
            continue
        if source == "book_close":
            if pr.get("close_line") is None or (pr.get("close_over") is None and pr.get("close_under") is None):
                continue
            close = {"line": pr["close_line"], "over": pr.get("close_over"), "under": pr.get("close_under")}
        else:
            same_book = pr.get("book") == b["book"]
            if same_book:
                close = {"line": pr["line"], "over": pr.get("over"), "under": pr.get("under")}
            elif pr.get("fair_line") is not None:
                close = {"line": pr["fair_line"], "over": pr.get("fair_over"), "under": pr.get("fair_under")}
                source = "consensus_pretip"
            else:
                close = {"line": pr["line"], "over": pr.get("over"), "under": pr.get("under")}
        close["source"] = source
        res = compute_clv(b, close)
        if res:
            closes[b["id"]] = res
            changed = True
    if changed:
        save(path, closes)
    return closes


def grade_bets(date, bets, box_rows_by_game):
    """Write-once grades from ESPN box scores. box_rows_by_game: espn game id -> rows (finished games only)."""
    path = os.path.join(GRADE_DIR, f"{date}.json")
    grades = load(path, {})
    changed = False
    for b in bets:
        if b["id"] in grades:
            continue
        rows = box_rows_by_game.get(str(b["game"]))
        if rows is None:
            continue
        nm = norm_name(b["player"])
        r = next((x for x in rows if norm_name(x["n"]) == nm), None)
        if r is None:
            parts = nm.split(" ")
            r = next((x for x in rows if x["t"] == b["team"] and norm_name(x["n"]).split(" ")[-1] == parts[-1]
                      and norm_name(x["n"])[0] == nm[0]), None)
        if r is None:
            grades[b["id"]] = {"result": "void", "actual": None, "profit": 0.0}
        else:
            comps = C.MARKET_BY_KEY[b["market"]][3]
            actual = sum(r[c] for c in comps)
            if actual == b["line"]:
                res = "push"
            elif (actual > b["line"]) == (b["side"] == "over"):
                res = "win"
            else:
                res = "loss"
            profit = {"win": round(b["units"] * (am_to_dec(b["price"]) - 1), 4), "loss": -b["units"],
                      "push": 0.0}[res]
            grades[b["id"]] = {"result": res, "actual": actual, "profit": profit}
        changed = True
    if changed:
        save(path, grades)
    return grades
