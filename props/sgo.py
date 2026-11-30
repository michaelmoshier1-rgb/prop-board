"""SportsGameOdds client + prop parsing. Every fetch is counted against the free-tier object budget."""
import time

import requests

from . import config as C
from .util import fnum, parse_am


class BudgetError(Exception):
    pass


def fetch_events(**params):
    """Returns (events, objects_used). Raises if no key."""
    if not C.SGO_API_KEY:
        raise BudgetError("SGO_API_KEY not set")
    q = {"leagueID": "NBA", "limit": 50}
    q.update({k: v for k, v in params.items() if v is not None})
    events, cursor, used = [], None, 0
    for _ in range(10):
        if cursor:
            q["cursor"] = cursor
        r = None
        for i in range(3):
            try:
                r = requests.get(f"{C.SGO_BASE}/events", params=q,
                                 headers={"x-api-key": C.SGO_API_KEY}, timeout=30)
                if r.status_code == 429:
                    time.sleep(7)
                    continue
                break
            except requests.RequestException:
                time.sleep(3)
        if r is None or r.status_code != 200:
            raise BudgetError(f"SGO error {getattr(r, 'status_code', 'n/a')}: {getattr(r, 'text', '')[:200]}")
        body = r.json()
        batch = body.get("data") or []
        events.extend(batch)
        used += len(batch)
        cursor = body.get("nextCursor")
        if not cursor:
            break
        time.sleep(6.5)  # stay under 10 requests/min
    return events, used


def game_lines(ev):
    """Home spread and game total from the event's own odds (free, same object)."""
    odds = ev.get("odds") or {}
    sp = odds.get("points-home-game-sp-home") or {}
    tot = odds.get("points-all-game-ou-over") or {}
    spread = fnum(sp.get("bookSpread")) if sp.get("bookSpread") is not None else fnum(sp.get("fairSpread"))
    total = fnum(tot.get("bookOverUnder")) if tot.get("bookOverUnder") is not None else fnum(tot.get("fairOverUnder"))
    return spread, total


def _book_entry(odd, book):
    e = (odd.get("byBookmaker") or {}).get(book)
    if not e or e.get("available") is False:
        return None
    price = parse_am(e.get("odds"))
    line = fnum(e.get("overUnder"))
    if price is None or line is None:
        return None
    return {"price": price, "line": line,
            "close_price": parse_am(e.get("closeOdds")), "close_line": fnum(e.get("closeOverUnder")),
            "open_price": parse_am(e.get("openOdds")), "open_line": fnum(e.get("openOverUnder"))}


def parse_props(ev):
    """List of prop markets on this event at the priority book."""
    odds = ev.get("odds") or {}
    players = ev.get("players") or {}
    teams = ev.get("teams") or {}
    team_side = {}
    for side in ("home", "away"):
        t = teams.get(side) or {}
        team_side[t.get("teamID")] = side
    pairs = {}
    for oid, o in odds.items():
        if o.get("betTypeID") != "ou" or o.get("periodID") != "game":
            continue
        stat, ent = o.get("statID"), o.get("statEntityID")
        if ent in ("home", "away", "all") or stat not in C.STAT_TO_MARKET:
            continue
        pairs.setdefault((ent, stat), {})[o.get("sideID")] = o
    out = []
    for (ent, stat), sides in pairs.items():
        ov, un = sides.get("over"), sides.get("under")
        if not ov:
            continue
        chosen = None
        for book in C.BOOK_PRIORITY:  # prefer a book with both sides at the same line
            bo = _book_entry(ov, book)
            bu = _book_entry(un, book) if un else None
            if bo and bu and bo["line"] == bu["line"]:
                chosen = (book, bo, bu)
                break
        if not chosen:
            for book in C.BOOK_PRIORITY:
                bo = _book_entry(ov, book)
                if bo:
                    chosen = (book, bo, None)
                    break
        if not chosen:
            continue
        book, bo, bu = chosen
        p = players.get(ent) or {}
        name = p.get("name") or " ".join(x for x in [p.get("firstName"), p.get("lastName")] if x) or ent
        out.append({
            "sgo_player": ent, "name": name, "team_side": team_side.get(p.get("teamID")),
            "market": C.STAT_TO_MARKET[stat][0], "book": book,
            "line": bo["line"], "over": bo["price"], "under": bu["price"] if bu else None,
            "close_line": bo["close_line"], "close_over": bo["close_price"],
            "close_under": bu["close_price"] if bu else None,
            "fair_line": fnum(ov.get("fairOverUnder")),
            "fair_over": parse_am(ov.get("fairOdds")),
            "fair_under": parse_am(un.get("fairOdds")) if un else None,
            "score": fnum(ov.get("score")),
        })
    return out


def summarize_event(ev):
    teams = ev.get("teams") or {}
    st = ev.get("status") or {}
    spread, total = game_lines(ev)
    return {
        "sgo_id": ev.get("eventID"),
        "home_name": ((teams.get("home") or {}).get("names") or {}).get("long"),
        "away_name": ((teams.get("away") or {}).get("names") or {}).get("long"),
        "starts": st.get("startsAt"), "started": st.get("started"),
        "finalized": st.get("finalized"), "spread": spread, "total": total,
        "props": parse_props(ev),
    }
