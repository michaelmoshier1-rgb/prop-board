"""Market agreement per prop type: does the market move from the opener toward the model by tip?

For every tracked prop (bet or not), in log-odds of the over at the opening line:
  x = model - opener,  y = close - opener.  slope = sum(x*y) / sum(x*x)
0.3 means the market moved 30% of the way to the model. Once a prop type has CALIB_MIN closed
props, its slope (clamped) becomes that prop type's model weight.
"""
import glob
import os

from . import config as C
from .bets import TRACK_DIR
from .util import load, logit


def stats():
    acc = {}
    for path in glob.glob(os.path.join(TRACK_DIR, "*.json")):
        for t in (load(path) or {}).values():
            if t.get("q_close") is None or t.get("q_open") is None or t.get("p_model") is None:
                continue
            a = acc.setdefault(t["market"], {"sxx": 0.0, "sxy": 0.0, "n": 0, "tow": 0, "mov": 0})
            o = logit(t["q_open"])
            x, y = logit(t["p_model"]) - o, logit(t["q_close"]) - o
            a["sxx"] += x * x
            a["sxy"] += x * y
            a["n"] += 1
            if abs(y) > 0.02 and abs(x) > 1e-9:
                a["mov"] += 1
                a["tow"] += (x * y > 0)
    out = {}
    for m in C.MARKETS:
        a = acc.get(m[0])
        if not a:
            out[m[0]] = {"n": 0, "slope": None, "toward": None, "moved": 0}
            continue
        out[m[0]] = {"n": a["n"], "slope": round(a["sxy"] / a["sxx"], 3) if a["sxx"] > 0 else None,
                     "toward": round(a["tow"] / a["mov"], 3) if a["mov"] else None, "moved": a["mov"]}
    return out


def weights(st=None):
    """market key -> (model weight, 'measured'|'default')."""
    st = st or stats()
    lo, hi = C.W_CLAMP
    out = {}
    for m in C.MARKETS:
        s = st.get(m[0]) or {}
        if s.get("n", 0) >= C.CALIB_MIN and s.get("slope") is not None:
            out[m[0]] = (min(hi, max(lo, s["slope"])), "measured")
        else:
            out[m[0]] = (C.MODEL_WEIGHT, "default")
    return out
