# Prop Board: NBA player props

Tabs: **Results** · Points · Rebounds · Assists · Blocks · Steals · Reb+Ast · Pts+Reb+Ast · Pts+Reb · Pts+Ast · 3-Pointers · Blk+Stl · Turnovers

- Every posted prop is priced against the model. A box glows **gold** when the model's hit probability beats the price's break-even by **5% or more**.
- At **9:00 AM ET** every gold spot locks at the book's line and price, flat 1u. Locked bets never change.
- The closing line is captured in the 25 minutes before tip. When the game is final, the book's official close replaces it if available. Bets are then graded from ESPN box scores and turn green or red.
- The Results page shows record, units, ROI, average CLV and beat-close %. It also has two charts (units vs. CLV-expected units, and CLV per bet), a by-prop-type table, a calibration table and the daily bet log.

## Setup (one time, about 10 min)

1. **Get a SportsGameOdds key.** Sign up at sportsgameodds.com on the free Amateur plan. It asks for a card but doesn't charge.
2. **Create a GitHub repo** called `prop-board` and upload everything in this folder. That includes the `.github` folder, which is hidden on a Mac. Press Cmd+Shift+. in Finder to show it.
3. **Add the key.** Go to repo Settings → Secrets and variables → Actions → New repository secret. Name it `SGO_API_KEY` and paste the key as the value.
4. **Turn on Pages.** Go to Settings → Pages → Deploy from a branch. Choose `main` and the `/docs` folder.
5. **Allow the bot to commit.** Go to Settings → Actions → General → Workflow permissions and choose "Read and write".
6. **Load last season (recommended).** Go to Actions → `backfill-prior-season` → Run workflow. It takes about 20–30 min. Every player's projection is then shrunk toward his own 2025-26 rates instead of a position average.
7. **First run.** Go to Actions → `update` → Run workflow. The first run pulls this season's box scores (a few minutes).
8. **Every 15 minutes.** In cron-job.org, copy your Sharp Board job and point it at this repo's `update` workflow:
   `POST https://api.github.com/repos/<you>/prop-board/actions/workflows/update.yml/dispatches` with body `{"ref":"main"}`. Use the same token header as the Sharp Board job.
9. Open `https://<you>.github.io/prop-board/` and add it to your iPhone home screen.

## Free-tier budget

The free plan allows 2,500 event objects per rolling 30 days. One NBA game is one object.

| Fetch | When | Objects/day (10 games) |
|---|---|---|
| Lock | first run at or after 9:00 ET | ~10 |
| Line refresh | 1 PM and 5 PM (board display only) | ~20 |
| Closing line | 25 min before each tip | ~10 |
| Official book close | ~75 min after each final | ~10 |

That's about 1,500 objects a month. Above 2,050 objects, the refreshes and official-close fetches are skipped automatically, so the lock and the pre-tip close always have room. Usage is shown at the bottom of the Results page.

## Settings (`props/config.py`)

- `EDGE_THRESHOLD`: gold cutoff (0.05)
- `BOOK_PRIORITY`: lock book order. Fanatics is listed first, but it isn't on the free tier, so locks go to FanDuel, then DraftKings.
- `MAX_PLAYS_PER_PLAYER`: 99 locks every gold spot. Set it to 1 to lock only the best edge per player, so you aren't stacking Points + PRA + P+A on the same guy.
- `SKIP_GTD`: questionable/day-to-day players are shown but not locked.
- `MARKET_BLEND`: weight on the de-vigged consensus price when it's at the same line (0.25).

## The model

1. **Minutes.** Recency-weighted minutes (5-game half-life) blended 70/30 with the season average.
   - Minutes from newly ruled-out teammates are redistributed to the rotation. Only absences the recent box scores don't already reflect count.
   - Back-to-back trim of 3% for 28+ minute players.
   - Blowout trim for starters when the spread is above 7.
2. **Rates.** Per-minute rates for each stat, Bayesian-shrunk toward last season's rate.
   - Rookies and players with no prior season shrink weakly toward their position average.
   - Noisier stats (steals, blocks) shrink harder.
3. **Usage.** Volume freed up by new absences goes mostly to high-usage teammates.
4. **Game context.**
   - Points and assists scale with the market-implied team total (from spread + total) vs. the team's recent scoring.
   - Rebounds, blocks, steals and turnovers scale with market pace and the opponent's allowed rates.
5. **Simulation.** 10,000 runs per player.
   - Minutes are drawn from a normal distribution, widened for minutes-estimate uncertainty and GTD tags.
   - Each stat is drawn from a negative binomial, with dispersion estimated from this season's data.
   - Rate uncertainty is drawn per simulation.
   - Combos are summed within each simulation, so they keep the shared-minutes correlation.
6. **Price.** P(over)/P(under) at the posted line, excluding pushes, blended 25% with consensus. Edge = probability − break-even of the price.

**CLV:** the de-vigged closing probability of our side minus the break-even of our locked price. When the line moved, the model's distribution converts the close back to our number.

## Files

- `data/locks/DATE.json`: write-once 9am locks
- `data/closes/`: closing lines and CLV
- `data/grades/`: write-once results
- `data/gamelogs.json`: this season's box scores (ESPN)
- `data/prior.json`: last season's totals
- `docs/`: the site
