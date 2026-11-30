"""One-time: last season's per-player totals, used as the shrinkage prior. ~20-30 min on GitHub Actions."""
import os
import time
from collections import defaultdict

from . import config as C, espn
from .util import daterange, load, save

OUT = os.path.join(C.DATA, "prior.json")


def main():
    tot = defaultdict(lambda: defaultdict(float))
    seen = set()
    a, b = C.PRIOR_SEASON
    for d in daterange(a, b):
        for g in espn.scoreboard(d):
            if g["season_type"] != 2 or not g["completed"] or g["espn_id"] in seen:
                continue
            seen.add(g["espn_id"])
            box = espn.boxscore(g["espn_id"])
            if not box:
                continue
            for r in box["rows"]:
                t = tot[r["n"]]
                t["gp"] += 1
                t["min"] += r["min"]
                for s in C.BASE_STATS:
                    t[s] += r[s]
            time.sleep(0.1)
        print(d, len(seen), "games", flush=True)
    save(OUT, {k: {kk: round(vv, 1) for kk, vv in v.items()} for k, v in tot.items()}, compact=True)
    print("players:", len(tot))


if __name__ == "__main__":
    main()
