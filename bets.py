"""Locking, closing-line capture, CLV and grading. Lock files are write-once; grades are write-once."""
import os

from . import config as C
from .util import am_to_dec, am_to_prob, devig, load, norm_name, now_et, save

LOCK_DIR = os.path.join(C.DATA, "locks")
CLOSE_DIR = os.path.join(C.DATA, "closes")
GRADE_DIR = os.path.join(C.DATA, "grades")
TRACK_DIR = os.path.join(C.DATA, "track")
LIVE_DIR = os.path.join(C.DATA, "live")        # latest pre-tip price of each placed bet (Today's CLV chart)
INTRA_DIR = os.path.join(C.DATA, "clv_intraday")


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


def track_path(date):
    return os.path.join(TRACK_DIR, f"{date}.json")


def lock_new(date, rows, now_et, scan):
    """Opener locks. Every prop not seen before is frozen now: tracked (for market agreement) and,
    if gold, bet on the model's side. Nothing already locked or tracked is ever changed.
    Returns the number of new bets."""
    from .util import to_et
    lpath, tpath = lock_path(date), track_path(date)
    lock = load(lpath) or {"date": date, "model_version": C.MODEL_VERSION, "edge_threshold": C.EDGE_THRESHOLD,
                           "rules": C.RULES_VERSION,
                           "bets": [], "scans": []}
    track = load(tpath, {})
    have = {(b["sgo_player"], b["market"]) for b in lock["bets"]}
    best_so_far = {}                       # player -> biggest edge already locked for this date
    for b in lock["bets"]:
        best_so_far[b["sgo_player"]] = max(best_so_far.get(b["sgo_player"], -1), b["edge"])
    cands = {}                             # player -> this scan's biggest-edge gold prop
    new_bets = 0
    for r in rows:
        key = f"{r['sgo_player']}|{r['market']}"
        if key in track:
            continue
        st = to_et(r["start_et"])
        if r["game_state"] != "pre" or (st and st <= now_et):
            continue
        track[key] = {"market": r["market"], "sgo_id": r["sgo_id"], "game": r["game"], "start_et": r["start_et"],
                      "player": r["player"], "line": r["line"], "over": r["over"], "under": r["under"],
                      "q_open": r["p_over_mkt"], "p_model": r["p_over_model"], "p_blend": r["p_over"],
                      "w_model": r.get("w_model"), "ladder": r["ladder"], "scan": scan,
                      "at": now_et.isoformat(timespec="minutes")}
        if not r["gold"] or (C.SKIP_GTD and r["status"] == "gtd") or (r["sgo_player"], r["market"]) in have:
            continue
        cur = cands.get(r["sgo_player"])
        if cur is None or (r["edge"], r["ev"]) > (cur["edge"], cur["ev"]):
            cands[r["sgo_player"]] = r
    # one bet per player: this scan's top-edge prop, and only if it beats what an earlier scan already locked
    for r in cands.values():
        if r["edge"] <= best_so_far.get(r["sgo_player"], -1):
            continue
        lock["bets"].append({
            "id": f"{date}|{r['sgo_player']}|{r['market']}",
            "date": date, "game": r["game"], "sgo_id": r["sgo_id"], "start_et": r["start_et"],
            "sgo_player": r["sgo_player"], "player": r["player"], "team": r["team"], "opp": r["opp"],
            "market": r["market"], "side": r["side"], "line": r["line"], "price": r["price"],
            "book": r["book"], "p_model": r["p_side"], "edge": r["edge"], "ev": r["ev"],
            "proj": r["proj"], "fair_line": r["fair_line"], "ladder": r["ladder"],
            "w_model": r.get("w_model"), "scan": scan, "locked_at": now_et.isoformat(),
            "units": C.UNIT,
        })
        new_bets += 1
    lock["scans"].append({"scan": scan, "at": now_et.isoformat(timespec="minutes")})
    lock["locked_at"] = now_et.isoformat()
    save(lpath, lock)
    save(tpath, track, compact=True)
    return new_bets


def record_track_closes(date, props_by_key):
    """Closing market for every tracked prop (from the pre-tip fetch), converted to the opening line."""
    tpath = track_path(date)
    track = load(tpath, {})
    changed = False
    for key, t in track.items():
        if t.get("q_close") is not None:
            continue
        sp, mk = key.rsplit("|", 1)
        pr = props_by_key.get((sp, mk))
        if not pr or pr.get("line") is None or pr.get("over") is None or pr.get("under") is None:
            continue
        q, _ = devig(am_to_prob(pr["over"]), am_to_prob(pr["under"]))
        d = pr["line"] - t["line"]
        if d != 0:
            p0, p1 = _ladder_over(t["ladder"], 0), _ladder_over(t["ladder"], d)
            if p0 is not None and p1 is not None:
                q = q + (p0 - p1)
        t["q_close"] = round(min(max(q, 0.01), 0.99), 4)
        t["close_line"] = pr["line"]
        changed = True
    if changed:
        save(tpath, track, compact=True)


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
            grades[b["id"]] = {"result": res, "actual": actual, "profit": profit,
                               "graded_at": now_et().isoformat(timespec="minutes")}
        changed = True
    if changed:
        save(path, grades)
    return grades


def record_live(date, bets_list, props_by_key, now):
    """Latest price for each placed bet from any fetch (scans, afternoon refreshes). Display only: never
    changes a bet, its close or its grade."""
    path = os.path.join(LIVE_DIR, f"{date}.json")
    live = load(path, {})
    for b in bets_list:
        pr = props_by_key.get((b["sgo_player"], b["market"]))
        if not pr or pr.get("line") is None:
            continue
        if pr.get("book") == b["book"] or pr.get("fair_line") is None:
            rec = {"line": pr["line"], "over": pr.get("over"), "under": pr.get("under")}
        else:
            rec = {"line": pr["fair_line"], "over": pr.get("fair_over"), "under": pr.get("fair_under")}
        rec["at"] = now.isoformat(timespec="minutes")
        rec["hist"] = (live.get(b["id"]) or {}).get("hist", []) + [
            {k: rec[k] for k in ("line", "over", "under", "at")}]   # every pull, for the early/late CLV split
        live[b["id"]] = rec
    os.makedirs(LIVE_DIR, exist_ok=True)
    save(path, live)


def clv_intraday(date, now):
    """Average no-vig CLV of the day's placed bets, one point per run: the pre-tip close once a game has one,
    otherwise the latest fetched price. Saved in data/clv_intraday/<date>.json for the chart."""
    lock = load(lock_path(date)) or {}
    bl = lock.get("bets") or []
    closes = load(os.path.join(CLOSE_DIR, f"{date}.json"), {})
    live = load(os.path.join(LIVE_DIR, f"{date}.json"), {})
    path = os.path.join(INTRA_DIR, f"{date}.json")
    hist = load(path, [])
    vals, n_close = [], 0
    for b in bl:
        if b["id"] in closes and closes[b["id"]].get("clv") is not None:
            vals.append(closes[b["id"]])
            n_close += 1
        elif b["id"] in live:
            c = compute_clv(b, dict(live[b["id"]], source="live"))
            if c:
                vals.append(c)
    if vals:
        pt = {"t": now.isoformat(timespec="minutes"), "avg": round(sum(v["clv"] for v in vals) / len(vals), 4),
              "ev": round(sum(v["clv_ev"] for v in vals) / len(vals), 4), "n": len(vals), "final": n_close}
        if not hist or hist[-1]["t"] != pt["t"]:
            hist.append(pt)
            os.makedirs(INTRA_DIR, exist_ok=True)
            save(path, hist, compact=True)
    return {"date": date, "points": hist}


def one_per_player(lock):
    """Apply the one-bet-per-player rule to a lock's existing bets, scan by scan in the order they were placed:
    each scan keeps only a player's biggest-edge prop, and a later scan's prop is kept only if its edge beats
    the biggest already kept for that player. The rest move to "dropped" (kept for the record, out of results)."""
    keep, dropped, best = [], lock.get("dropped", []), {}
    by_scan = {}
    for b in lock.get("bets", []):
        by_scan.setdefault(b.get("locked_at", ""), []).append(b)
    for at in sorted(by_scan):
        top = {}
        for b in by_scan[at]:
            cur = top.get(b["sgo_player"])
            if cur is None or (b["edge"], b.get("ev") or 0) > (cur["edge"], cur.get("ev") or 0):
                top[b["sgo_player"]] = b
        for b in by_scan[at]:
            pl = b["sgo_player"]
            if top[pl] is b and b["edge"] > best.get(pl, -1):
                keep.append(b)
                best[pl] = b["edge"]
            else:
                dropped.append(dict(b, dropped_reason="one per player"))
    return keep, dropped


def apply_one_per_player():
    """One-time pass over every lock since RESULTS_SINCE. Returns the dates changed."""
    import glob as _g
    changed = []
    for path in sorted(_g.glob(os.path.join(LOCK_DIR, "*.json"))):
        lock = load(path) or {}
        date = lock.get("date")
        if not date or date < C.RESULTS_SINCE or lock.get("one_per_player"):
            continue
        keep, dropped = one_per_player(lock)
        n0 = len(lock.get("bets", []))
        lock.update(bets=keep, dropped=dropped, one_per_player=True)
        save(path, lock)
        if len(keep) != n0:
            changed.append(date)
    return changed


def rescore_locks(weights):
    """When the bet rules change (RULES_VERSION), re-score every placed bet once with the new trust weight,
    edge cutoff (overs +1%) and price limits, using the prices it was placed at. Bets that no longer qualify
    move to the lock's "dropped" list (kept for the record, left out of results). Returns the dates changed."""
    import glob as _g
    import math as _m
    lg = lambda p: _m.log(min(max(p, 1e-4), 1 - 1e-4) / (1 - min(max(p, 1e-4), 1 - 1e-4)))
    il = lambda x: 1 / (1 + _m.exp(-x))
    changed = []
    for path in sorted(_g.glob(os.path.join(LOCK_DIR, "*.json"))):
        lock = load(path) or {}
        date = lock.get("date")
        if not date or date < C.RESULTS_SINCE or lock.get("rules", 1) >= C.RULES_VERSION:
            continue
        track = load(track_path(date), {})
        keep, dropped = [], lock.get("dropped", [])
        for b in lock.get("bets", []):
            t = track.get(f"{b['sgo_player']}|{b['market']}")
            if not t or t.get("p_model") is None or t.get("q_open") is None:
                keep.append(b)          # nothing to re-score against: leave it as placed
                continue
            w = weights.get(b["market"], C.MODEL_WEIGHT)
            p_over = il(w * lg(t["p_model"]) + (1 - w) * lg(t["q_open"]))
            p = p_over if b["side"] == "over" else 1 - p_over
            edge = p - am_to_prob(b["price"])
            if not (C.MIN_ODDS <= b["price"] <= C.MAX_ODDS) or edge < C.edge_needed(b["side"]):
                dropped.append(dict(b, dropped_reason="rules v%d" % C.RULES_VERSION))
                continue
            b.update(p_model=round(p, 4), edge=round(edge, 4), w_model=w,
                     ev=round(p * (am_to_dec(b["price"]) - 1) - (1 - p), 4), rescored=C.RULES_VERSION)
            keep.append(b)
        lock.update(bets=keep, dropped=dropped, rules=C.RULES_VERSION, edge_threshold=C.EDGE_THRESHOLD)
        save(path, lock)
        changed.append(date)
    return changed
