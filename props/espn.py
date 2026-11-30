"""Free ESPN endpoints: schedule/scores, box scores (game logs + grading), injuries."""
import time

import requests

from .util import norm_name, to_et

SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary"
INJURIES = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
HEADERS = {"User-Agent": "Mozilla/5.0 (prop-board)"}


def _get(url, params=None, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                return r.json()
        except (requests.RequestException, ValueError):
            pass
        time.sleep(1.5 * (i + 1))
    return None


def scoreboard(date_ymd):
    """Games on a date (YYYY-MM-DD). Returns list of dicts."""
    data = _get(SCOREBOARD, {"dates": date_ymd.replace("-", ""), "limit": 50}) or {}
    games = []
    for e in data.get("events", []):
        comp = (e.get("competitions") or [{}])[0]
        teams = {}
        for c in comp.get("competitors", []):
            t = c.get("team", {})
            teams[c.get("homeAway")] = {
                "abbr": t.get("abbreviation"), "name": t.get("displayName"),
                "score": c.get("score"),
            }
        if "home" not in teams or "away" not in teams:
            continue
        st = e.get("status", {}).get("type", {})
        spread = total = None
        odds = (comp.get("odds") or [{}])[0] if comp.get("odds") else {}
        if odds:
            total = odds.get("overUnder")
            spread = odds.get("spread")  # home-perspective on ESPN
        games.append({
            "espn_id": e.get("id"),
            "start": e.get("date"),
            "start_et": to_et(e.get("date")).isoformat() if e.get("date") else None,
            "season_type": (e.get("season") or {}).get("type"),
            "state": st.get("state"),           # pre / in / post
            "completed": bool(st.get("completed")),
            "detail": st.get("shortDetail"),
            "home": teams["home"]["abbr"], "away": teams["away"]["abbr"],
            "home_name": teams["home"]["name"], "away_name": teams["away"]["name"],
            "home_score": teams["home"]["score"], "away_score": teams["away"]["score"],
            "espn_spread": spread, "espn_total": total,
        })
    return games


def _mins(s):
    if s in (None, "", "--"):
        return 0.0
    s = str(s)
    if ":" in s:
        m, sec = s.split(":")[:2]
        return float(m) + float(sec) / 60
    try:
        return float(s)
    except ValueError:
        return 0.0


def _made(s):
    try:
        return float(str(s).split("-")[0])
    except (ValueError, IndexError):
        return 0.0


def _att(s):
    try:
        return float(str(s).split("-")[1])
    except (ValueError, IndexError):
        return 0.0


def _num(s):
    try:
        return float(str(s).replace("+", ""))
    except ValueError:
        return 0.0


def boxscore(event_id):
    """Player rows for a finished game, or None if unavailable."""
    data = _get(SUMMARY, {"event": event_id})
    if not data:
        return None
    header = data.get("header", {})
    comp = (header.get("competitions") or [{}])[0]
    date = comp.get("date")
    season_type = (header.get("season") or {}).get("type")
    side = {}
    for c in comp.get("competitors", []):
        side[c.get("team", {}).get("abbreviation")] = c.get("homeAway")
    abbrs = list(side.keys())
    rows = []
    for tb in data.get("boxscore", {}).get("players", []):
        team = tb.get("team", {}).get("abbreviation")
        opp = next((a for a in abbrs if a != team), None)
        for grp in tb.get("statistics", []):
            labels = [str(l).upper() for l in grp.get("labels", [])]
            for a in grp.get("athletes", []):
                stats = a.get("stats") or []
                if a.get("didNotPlay") or not stats:
                    continue
                st = dict(zip(labels, stats))
                mins = _mins(st.get("MIN"))
                if mins <= 0:
                    continue
                ath = a.get("athlete", {})
                rows.append({
                    "g": str(event_id), "d": to_et(date).strftime("%Y-%m-%d") if date else None,
                    "t": team, "o": opp, "h": 1 if side.get(team) == "home" else 0,
                    "id": str(ath.get("id")), "n": ath.get("displayName"),
                    "pos": (ath.get("position") or {}).get("abbreviation", ""),
                    "s": 1 if a.get("starter") else 0,
                    "min": round(mins, 1),
                    "pts": _num(st.get("PTS", 0)), "reb": _num(st.get("REB", 0)),
                    "oreb": _num(st.get("OREB", 0)),
                    "ast": _num(st.get("AST", 0)), "stl": _num(st.get("STL", 0)),
                    "blk": _num(st.get("BLK", 0)), "tov": _num(st.get("TO", 0)),
                    "fg3m": _made(st.get("3PT")), "fg3a": _att(st.get("3PT")),
                    "fga": _att(st.get("FG")), "fta": _att(st.get("FT")),
                })
    return {"season_type": season_type, "rows": rows}


def injuries():
    """normalized player name -> {'status': out|gtd|ok, 'raw': str, 'team': str}"""
    data = _get(INJURIES) or {}
    out = {}
    for team in data.get("injuries", []):
        tname = team.get("displayName")
        for inj in team.get("injuries", []):
            ath = inj.get("athlete", {})
            name = ath.get("displayName")
            raw = (inj.get("status") or "").strip()
            fant = ((inj.get("details") or {}).get("fantasyStatus") or {}).get("description", "")
            r = (raw + " " + fant).lower()
            if "out" in r or "doubtful" in r or "suspend" in r:
                status = "out"
            elif "probable" in r:
                status = "ok"
            elif r.strip():
                status = "gtd"
            else:
                continue
            out[norm_name(name)] = {"status": status, "raw": raw or fant, "team": tname,
                                    "note": inj.get("shortComment", "")}
    return out
