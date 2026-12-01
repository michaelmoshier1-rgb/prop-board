"""Entry point. Safe to run every 15 minutes: odds are only fetched at lock, refresh, pre-tip and post-game moments."""
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

from . import bets, config as C, espn, sgo, site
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
    lock = load(bets.lock_path(date))
    if not lock or not lock["bets"]:
        return
    bl = lock["bets"]
    closed = set(state.setdefault("closed", {}).setdefault(date, []))
    finals = set(state.setdefault("final_checked", {}).setdefault(date, []))
    seen = state.setdefault("completed_seen", {})
    by_game = {}
    for b in bl:
        by_game.setdefault(b["sgo_id"], []).append(b)

    # pre-tip snapshot = closing line
    due = []
    for sid, gb in by_game.items():
        if sid in closed:
            continue
        st = to_et(gb[0]["start_et"])
        mins = (st - now).total_seconds() / 60 if st else None
        if mins is not None and -5 <= mins <= C.CLOSE_WINDOW_MIN:
            due.append(sid)
    if due and C.SGO_API_KEY:
        try:
            evs = sgo_fetch(state, now, "pre-tip close", eventIDs=",".join(due))
            bets.record_closes(date, [b for s in due for b in by_game[s]], props_index(evs), "pretip")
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


def main():
    now = now_et()
    slate = slate_date(now)
    state = load(STATE, {})
    log(f"run for slate {slate}")

    gl = update_gamelogs(now)
    prior = load(PRIOR, {})
    espn_games = espn.scoreboard(slate)
    injuries = espn.injuries()
    lines_path = os.path.join(LINES_DIR, f"{slate}.json")
    snapshot = load(lines_path)

    if slate == ymd(now) and bets.archive_stale_lock(slate, now):
        log(f"archived old-model lock for {slate}; re-locking at current lines")
    pre = [g for g in espn_games if g["state"] == "pre"]
    need_lock = (not bets.is_locked(slate)) and now.hour >= C.LOCK_HOUR and slate == ymd(now) and pre
    refreshed = state.setdefault("refreshed", {}).setdefault(slate, [])
    refresh_due = (now.hour in C.REFRESH_HOURS and now.hour not in refreshed and pre
                   and objects_used(state, now) < C.OBJECT_SOFT_CAP)

    fetched_now = False
    if (need_lock or refresh_due) and C.SGO_API_KEY:
        a, b = window_utc(slate)
        try:
            evs = sgo_fetch(state, now, "lock" if need_lock else "refresh", startsAfter=a, startsBefore=b)
            snapshot = {"fetched_at": now.isoformat(), "events": [sgo.summarize_event(e) for e in evs]}
            save(lines_path, snapshot)
            fetched_now = True
            if refresh_due:
                refreshed.append(now.hour)
        except sgo.BudgetError as e:
            log("odds fetch failed:", e)
    elif need_lock:
        log("SGO_API_KEY missing - cannot fetch lines")

    rows, games = [], []
    if snapshot:
        model = Model(gl["rows"], prior, slate)
        rows, _, games = price_rows(model, espn_games, snapshot, injuries, slate)
        log(f"priced {len(rows)} props, {sum(r['gold'] for r in rows)} gold")
        if need_lock and fetched_now:
            locked = bets.write_locks(slate, rows, now)
            log(f"locked {len(locked)} bets for {slate}")

    flipped = bets.migrate_to_fade()
    if flipped:
        log(f"flipped old locks to fade side: {', '.join(flipped)}")
    # closes + grading for today's and yesterday's slates
    prev = ymd(datetime.strptime(slate, "%Y-%m-%d") - timedelta(days=1))
    for date in (prev, slate):
        if not os.path.exists(bets.lock_path(date)):
            continue
        g_list = espn_games if date == slate else espn.scoreboard(date)
        handle_closes_and_grades(state, now, date, {str(g["espn_id"]): g for g in g_list}, gl)

    state["last_run"] = now.isoformat()
    state["objects_30d"] = objects_used(state, now)
    save(STATE, state)
    site.build(now, slate, espn_games, snapshot, rows, games, injuries, state)
    log("done")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
