"""Prop Board settings. Change values here; everything else reads from this file."""
import os

# ---- Odds feed (SportsGameOdds, free Amateur tier) ----
SGO_API_KEY = os.environ.get("SGO_API_KEY", "").strip()
SGO_BASE = "https://api.sportsgameodds.com/v2"
# Books used, in priority order. Only these books are priced and locked; props they don't offer are skipped.
# Fanatics isn't on the free tier, so on the free plan everything comes from FanDuel.
BOOK_PRIORITY = ["fanatics", "fanduel"]
OBJECT_BUDGET = 2500          # free tier: 2,500 event objects per rolling 30 days
OBJECT_SOFT_CAP = 2050        # above this, optional fetches (midday refresh, post-game close) are skipped
USE_SGO_FINAL_CLOSE = True    # one post-game fetch per game for the book's official closing line

# ---- Schedule (Eastern) ----
# Props lock at the OPENER: each prop is frozen (bet or no bet) the first time a scan sees it posted.
NIGHT_SCAN_HOUR = 23          # 11pm ET: scan tomorrow's slate (props FanDuel has already posted)
DAY_SCAN_HOURS = [8, 11]      # 8am and 11am ET: scan today's slate again for props posted since
REFRESH_HOURS = [13, 15, 17]   # 1, 3, 5pm ET: re-price today's placed bets for the Today's CLV chart (no new bets)
CLOSE_WINDOW_MIN = 12         # closing-line snapshot ~10 min before tip (window covers every 15-min run; catches lineup news)
EARLY_CUTOFF_HOUR = 17        # CLV timing split: placed -> last price before 5pm = early, after that -> close = late
SLATE_ROLLOVER_HOUR = 6       # before 6am ET the board still shows last night's slate

# ---- Betting rules ----
EDGE_THRESHOLD = 0.03          # gold = blended win prob minus break-even prob of the price >= 3% (unders)
MODEL_WEIGHT = 0.25            # trust in the model vs. the de-vigged market (logit space); market gets the rest.
                              # Replaced per prop type by the measured market agreement once CALIB_MIN props closed.
CALIB_MIN = 300
BIAS_MIN_PROPS = 15           # props of a type on the slate needed before its median model-vs-market gap is removed
W_CLAMP = (0.10, 0.60)
MAX_PLAYS_PER_PLAYER = 99     # no cap: every gold spot locks, several per player allowed
SKIP_GTD = True               # don't lock questionable / day-to-day players
MAX_ODDS = 200                # ignore prices longer than +200 / shorter than MIN_ODDS
MIN_ODDS = -150                # no prices shorter than -150 (heavy juice = heavy hold)
OVER_EXTRA_EDGE = 0.01         # overs need 1% more edge (books shade overs; early data agrees)
RULES_VERSION = 2              # bump when the bet rules change: placed bets are re-scored once and any that no longer qualify are dropped
UNIT = 1.0                    # flat 1u risk per bet
RESULTS_SINCE = "2026-12-01"  # Results/Bet Log count bets from this date on (older fade-mode bets stay in data/ but are hidden)
GAME_HOURS = 2.6              # typical tip-to-final time, used to place old results on the P&L chart

# ---- Model ----
# Bump when the model changes. If today's lock came from an older version and no game has
# started yet, the old lock is archived (data/locks_archive/) and today's plays re-lock at current lines.
MODEL_VERSION = 4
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


def edge_needed(side):
    return EDGE_THRESHOLD + (OVER_EXTRA_EDGE if side == "over" else 0.0)
