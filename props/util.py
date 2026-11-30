import json
import math
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def now_et():
    override = os.environ.get("PROPS_NOW")  # for testing: "2026-11-30T09:05"
    if override:
        return datetime.fromisoformat(override).replace(tzinfo=ET)
    return datetime.now(ET)


def to_et(iso):
    if not iso:
        return None
    s = iso.replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        d = datetime.strptime(iso[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(ET)


def ymd(d):
    return d.strftime("%Y-%m-%d")


def daterange(a, b):
    """Inclusive list of YYYY-MM-DD between two YYYY-MM-DD strings."""
    da = datetime.strptime(a, "%Y-%m-%d")
    db = datetime.strptime(b, "%Y-%m-%d")
    out = []
    while da <= db:
        out.append(da.strftime("%Y-%m-%d"))
        da += timedelta(days=1)
    return out


def load(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path, obj, compact=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as f:
        if compact:
            json.dump(obj, f, separators=(",", ":"))
        else:
            json.dump(obj, f, indent=1)
    os.replace(tmp, path)


SUFFIX = re.compile(r"\b(jr|sr|ii|iii|iv|v)\b")


def norm_name(name):
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.lower().replace(".", "").replace("'", "").replace("-", " ")
    s = SUFFIX.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def nickname(team_name):
    """'Portland Trail Blazers' -> 'blazers', 'LA Clippers' -> 'clippers'."""
    return norm_name(team_name).split(" ")[-1] if team_name else ""


# ---- odds math ----
def am_to_prob(a):
    a = float(a)
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def am_to_dec(a):
    a = float(a)
    return 1 + a / 100 if a > 0 else 1 + 100 / -a


def parse_am(x):
    if x is None or x == "":
        return None
    try:
        v = float(str(x).replace("+", ""))
    except ValueError:
        return None
    if -100 < v < 100:
        return None
    return int(round(v))


def devig(p_a, p_b):
    s = p_a + p_b
    return (p_a / s, p_b / s) if s > 0 else (None, None)


def logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def inv_logit(x):
    return 1 / (1 + math.exp(-x))


def fnum(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None
