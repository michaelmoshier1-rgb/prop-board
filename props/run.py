"""Entry point. Safe to run every 15 minutes: odds are only fetched at opener scans, pre-tip and post-game."""
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

from . import bets, calib, config as C, espn, sgo, site
from .board import price_rows
from .model import Model
from .util import daterange, load, now_et, save, to_et, ymd, ET

STATE = os.path.join(C.DATA, "state.json")
GAMELOGS = os.path.join(C.DATA, "gamelogs.json")
PRIOR = os.path.join(C.DATA, "prior.json")
LINES_DIR = os.path.join(C.DATA, "lines")


def log(*a):
    print(f"[{now_et().strftime('%H:%M:%S')}]", *a, flush=True)


# ---------- budget ----------
def objects_used(state, now):
    cutoff = (now - timedelta(days=30)).isoformat()
    state["objects"] = [x for x in state.get("objects", []) if x[0] >= cutoff]
    return sum(n for _, n in state["objects"])


def sgo_fetch(state, now, label, **params):
    events, n = sgo.fetch_events(**params)
    state.setdefault("objects", []).append([now.isoformat(), n])
    log(f"SGO {label}: {len(events)} events, {n} objects (30-day total {objects_used(state, now)})")
    return events


# ---------- game logs ----------
def update_gamelogs(now):
    gl = load(GAMELOGS, {"rows": [], "games": [], "scanned_through": None})
    have = set(gl["games"])
    start = C.SEASON_START
    if gl.get("scanned_through"):
        start = ymd(datetime.strptime(gl["scanned_through"], "%Y-%m-%d") - timedelta(days=1))
    today = ymd(now)
    added = 0
    for d in daterange(max(start, C.SEASON_START), today):
        for g in espn.scoreboard(d):
            if g["season_type"] not in (2, None) or not g["completed"] or g["espn_id"] in have:
                continue
            b = espn.boxscore(g["espn_id"])
            if not b or not b["rows"]:
                continue
            gl["rows"].extend(b["rows"])
            gl["games"].append(g["espn_id"])
            have.add(g["espn_id"])
            added += 1
            time.sleep(0.15)
    gl["scanned_through"] = ymd(now - timedelta(days=1))
    if added:
        save(GAMELOGS, gl, compact=True)
        log(f"game logs: +{added} games ({len(gl['games'])} total)")
    elif not os.path.exists(GAMELOGS):
        save(GAMELOGS, gl, compact=True)
    return gl


def slate_date(now):
    return ymd(now - timedelta(days=1)) if now.hour < C.SLATE_ROLLOVER_HOUR else ymd(now)


def window_utc(date):
    d = datetime.strptime(date, "%Y-%m-%d").replace(hour=6, tzinfo=ET)
    a = d.astimezone(timezone.utc)
    b = (d + timedelta(days=1)).astimezone(timezone.utc)
    return a.strftime("%Y-%m-%dT%H:%M:%SZ"), b.strftime("%Y-%m-%dT%H:%M:%SZ")


def props_index(events):
    idx = {}
    for ev in events:
        for p in sgo.parse_props(ev):
            idx[(p["sgo_player"], p["market"])] = p
    return idx


def handle_closes_and_grades(state, now, date, games_by_espn, gl):
    lock = load(bets.lock_path(date)) or {}
    track = load(bets.track_path(date), {})
    bl = lock.get("bets") or []
    if not bl and not track:
        return
    closed = set(state.setdefault("closed", {}).setdefault(date, []))
    finals = set(state.setdefault("final_checked", {}).setdefault(date, []))
    seen = state.setdefault("completed_seen", {})
    by_game = {}
    for b in bl:
        by_game.setdefault(b["sgo_id"], []).append(b)
    starts = {t["sgo_id"]: t["start_et"] for t in track.values()}
    for b in bl:
        starts.setdefault(b["sgo_id"], b["start_et"])

    # pre-tip snapshot = closing line (for bets and for every tracked prop)
    due = []
    for sid, start in starts.items():
        if sid in closed:
            continue
        st = to_et(start)
        mins = (st - now).total_seconds() / 60 if st else None
        if mins is not None and -5 <= mins <= C.CLOSE_WINDOW_MIN:
            due.append(sid)
    if due and C.SGO_API_KEY:
        try:
            evs = sgo_fetch(state, now, "pre-tip close", eventIDs=",".join(due))
            idx = props_index(evs)
            bets.record_closes(date, [b for s in due for b in by_game.get(s, [])], idx, "pretip")
            bets.record_track_closes(date, idx)
            closed.update(due)
        except sgo.BudgetError as e:
            log("close fetch failed:", e)

    # post-game: official book close (optional) then grade
    box = {}
    rows_by_game = {}
    for r in gl["rows"]:
        rows_by_game.setdefault(r["g"], []).append(r)
    for sid, gb in by_game.items():
        g = games_by_espn.get(str(gb[0]["game"]))
        if not g or not g["completed"]:
            continue
        gid = str(gb[0]["game"])
        seen.setdefault(gid, now.isoformat())
        if gid in rows_by_game:
            box[gid] = rows_by_game[gid]
        else:
            b = espn.boxscore(gid)
            if b and b["rows"]:
                box[gid] = b["rows"]
        mins_since = (now - datetime.fromisoformat(seen[gid])).total_seconds() / 60
        if sid not in finals and mins_since >= 75:
            if C.USE_SGO_FINAL_CLOSE and C.SGO_API_KEY and objects_used(state, now) < C.OBJECT_SOFT_CAP:
                try:
                    evs = sgo_fetch(state, now, "book close", eventIDs=sid, includeOpenCloseOdds="true")
                    bets.record_closes(date, gb, props_index(evs), "book_close", override=True)
                except sgo.BudgetError as e:
                    log("final close fetch failed:", e)
            finals.add(sid)
    if box:
        bets.grade_bets(date, bl, box)
    state["closed"][date] = sorted(closed)
    state["final_checked"][date] = sorted(finals)


def scans_due(now, state):
    """(slate date, scan id) pairs whose time has come and that haven't run yet."""
    today = ymd(now)
    out = []
    if now.hour >= C.NIGHT_SCAN_HOUR:
        out.append((ymd(now + timedelta(days=1)), "night"))
    for h in C.DAY_SCAN_HOURS:
        if now.hour >= h:
            out.append((today, f"am{h}"))
    done = state.setdefault("scans", {})
    due = [(d, s) for d, s in out if s not in done.get(d, [])]
    # catching up (several scans for one date due at once): one fetch, mark the earlier ones done
    latest = {}
    for d, s in due:
        if d in latest:
            done.setdefault(d, []).append(latest[d])
        latest[d] = s
    return list(latest.items())


def main():
    now = now_et()
    slate = slate_date(now)
    state = load(STATE, {})
    log(f"run for slate {slate}")

    gl = update_gamelogs(now)
    prior = load(PRIOR, {})
    espn_games = espn.scoreboard(slate)
    injuries = espn.injuries()
    if slate == ymd(now) and bets.archive_stale_lock(slate, now):
        log(f"archived old-model lock for {slate}; today's props re-lock at the next scan")
        state.setdefault("scans", {}).pop(slate, None)
    cal = calib.stats()
    W = calib.weights(cal)
    wts = {k: v[0] for k, v in W.items()}
    rescored = bets.rescore_locks(wts)
    trimmed = bets.apply_one_per_player()
    if trimmed:    # one bet per player: today's CLV chart restarts for the trimmed dates
        for f in [os.path.join(C.DATA, "confidence.json")] + [os.path.join(bets.INTRA_DIR, f"{d}.json") for d in trimmed]:
            if os.path.exists(f):
                os.remove(f)
        log(f"one bet per player applied to: {', '.join(trimmed)}")
    if rescored:   # results charts restart from the re-scored bets
        for f in [os.path.join(C.DATA, "confidence.json")] + [os.path.join(bets.INTRA_DIR, f"{d}.json") for d in rescored]:
            if os.path.exists(f):
                os.remove(f)
        log(f"re-scored placed bets under rules v{C.RULES_VERSION}: {', '.join(rescored)}")

    # opener scans: lock every newly posted prop (bet or no bet)
    for date, scan in scans_due(now, state):
        games = espn_games if date == slate else espn.scoreboard(date)
        pre = [g for g in games if g["state"] == "pre"]
        if not pre:
            state["scans"].setdefault(date, []).append(scan)
            continue
        if not C.SGO_API_KEY:
            log("SGO_API_KEY missing - cannot fetch lines")
            break
        if objects_used(state, now) + len(pre) > C.OBJECT_BUDGET:
            log(f"scan {scan} {date} skipped: free-tier budget")
            continue
        a, b = window_utc(date)
        try:
            evs = sgo_fetch(state, now, f"opener scan {scan} {date}", startsAfter=a, startsBefore=b)
        except sgo.BudgetError as e:
            log("odds fetch failed:", e)
            continue
        snap = {"fetched_at": now.isoformat(), "events": [sgo.summarize_event(e) for e in evs]}
        save(os.path.join(LINES_DIR, f"{date}.json"), snap)
        model = Model(gl["rows"], prior, date)
        rows, _, _ = price_rows(model, games, snap, injuries, date, wts)
        n = bets.lock_new(date, rows, now, scan)
        bets.record_live(date, (load(bets.lock_path(date)) or {}).get("bets") or [], props_index(evs), now)
        state["scans"].setdefault(date, []).append(scan)
        log(f"scan {scan} {date}: {len(rows)} props priced, {n} new bets locked")

    # afternoon refreshes (1, 3, 5pm): re-price today's placed bets for the Today's CLV chart. No new bets.
    if slate == ymd(now) and C.SGO_API_KEY:
        done = state.setdefault("refreshes", {}).setdefault(slate, [])
        due_h = [h for h in C.REFRESH_HOURS if now.hour >= h and h not in done]
        if due_h:
            done.extend(due_h)   # catching up after a gap = one fetch, not several
            lk = (load(bets.lock_path(slate)) or {}).get("bets") or []
            closed = set(state.get("closed", {}).get(slate, []))
            ids = sorted({b["sgo_id"] for b in lk if b["sgo_id"] not in closed
                          and (to_et(b.get("start_et")) or now) > now})
            if ids and objects_used(state, now) + len(ids) <= C.OBJECT_SOFT_CAP:
                try:
                    evs = sgo_fetch(state, now, f"live refresh {due_h[-1]}h", eventIDs=",".join(ids))
                    bets.record_live(slate, lk, props_index(evs), now)
                except sgo.BudgetError as e:
                    log("live refresh failed:", e)
            elif ids:
                log("live refresh skipped: free-tier budget")

    # board for the current slate (latest scan's lines)
    snapshot = load(os.path.join(LINES_DIR, f"{slate}.json"))
    rows, games = [], []
    if snapshot:
        model = Model(gl["rows"], prior, slate)
        rows, _, games = price_rows(model, espn_games, snapshot, injuries, slate, wts)

    # closes + grading for today's and yesterday's slates
    prev = ymd(datetime.strptime(slate, "%Y-%m-%d") - timedelta(days=1))
    for date in (prev, slate):
        if not os.path.exists(bets.lock_path(date)) and not os.path.exists(bets.track_path(date)):
            continue
        g_list = espn_games if date == slate else espn.scoreboard(date)
        handle_closes_and_grades(state, now, date, {str(g["espn_id"]): g for g in g_list}, gl)

    state["last_run"] = now.isoformat()
    state["objects_30d"] = objects_used(state, now)
    save(STATE, state)
    site.build(now, slate, espn_games, snapshot, rows, games, injuries, state, calib.stats(), W)
    log("done")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
