"""Prop Board settings. Change values here; everything else reads from this file."""
import os

# ---- Odds feed (SportsGameOdds, free Amateur tier) ----
SGO_API_KEY = os.environ.get("SGO_API_KEY", "").strip()
SGO_BASE = "https://api.sportsgameodds.com/v2"
# Lock book priority. Fanatics is not on the free tier, so FanDuel is used until you upgrade.
BOOK_PRIORITY = ["fanatics", "fanduel", "draftkings", "betmgm", "caesars",
                 "espnbet", "williamhill", "pointsbet", "unibet", "bovada"]
OBJECT_BUDGET = 2500          # free tier: 2,500 event objects per rolling 30 days
OBJECT_SOFT_CAP = 2050        # above this, optional fetches (midday refresh, post-game close) are skipped
USE_SGO_FINAL_CLOSE = True    # one post-game fetch per game for the book's official closing line

# ---- Schedule (Eastern) ----
LOCK_HOUR = 9                 # bets lock at the first run at/after 9:00 ET
REFRESH_HOURS = [13, 17]      # extra line refreshes for the board display (locks never change)
CLOSE_WINDOW_MIN = 25         # take the closing-line snapshot in the 25 min before tip
SLATE_ROLLOVER_HOUR = 6       # before 6am ET the board still shows last night's slate

# ---- Betting rules ----
EDGE_THRESHOLD = 0.05         # gold = model win prob minus break-even prob of the price >= 5%
MARKET_BLEND = 0.25           # weight on the de-vigged consensus (logit space) when it's at the same line
MAX_PLAYS_PER_PLAYER = 99     # lock every gold spot; set to 1 to lock only the best edge per player
SKIP_GTD = True               # don't lock questionable / day-to-day players
MAX_ODDS = 200                # ignore prices longer than +200 / shorter than -250
MIN_ODDS = -250
UNIT = 1.0                    # flat 1u risk per bet

# ---- Model ----
# Bump when the model changes. If today's lock came from an older version and no game has
# started yet, the old lock is archived (data/locks_archive/) and today's plays re-lock at current lines.
MODEL_VERSION = 2
N_SIMS = 10000
MIN_PROJ_MINUTES = 10
SEASON_START = "2026-10-01"   # scan start for current-season box scores (preseason filtered out)
PRIOR_SEASON = ("2025-10-15", "2026-04-20")

# key, tab label, SGO statID, components
MARKETS = [
    ("pts", "Points", "points", ["pts"]),
    ("reb", "Rebounds", "rebounds", ["reb"]),
    ("ast", "Assists", "assists", ["ast"]),
    ("blk", "Blocks", "blocks", ["blk"]),
    ("stl", "Steals", "steals", ["stl"]),
    ("ra", "Reb+Ast", "rebounds+assists", ["reb", "ast"]),
    ("pra", "Pts+Reb+Ast", "points+rebounds+assists", ["pts", "reb", "ast"]),
    ("pr", "Pts+Reb", "points+rebounds", ["pts", "reb"]),
    ("pa", "Pts+Ast", "points+assists", ["pts", "ast"]),
    ("fg3m", "3-Pointers", "threePointersMade", ["fg3m"]),
    ("bs", "Blk+Stl", "blocks+steals", ["blk", "stl"]),
    ("tov", "Turnovers", "turnovers", ["tov"]),
]
BASE_STATS = ["pts", "reb", "ast", "fg3m", "blk", "stl", "tov"]
STAT_TO_MARKET = {m[2]: m for m in MARKETS}
MARKET_BY_KEY = {m[0]: m for m in MARKETS}

# Bayesian shrinkage strength (pseudo-minutes of prior) per base stat - noisier stats shrink harder
PSEUDO_MIN = {"pts": 250, "reb": 300, "ast": 300, "fg3m": 450, "blk": 650, "stl": 750, "tov": 450}
# Fallback dispersion (variance / mean, conditional on minutes) if not enough data to estimate
DEFAULT_PHI = {"pts": 1.9, "reb": 1.35, "ast": 1.4, "fg3m": 1.25, "blk": 1.3, "stl": 1.1, "tov": 1.15}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
DOCS = os.path.join(ROOT, "docs")
