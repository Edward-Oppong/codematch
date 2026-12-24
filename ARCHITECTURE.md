# How a pick gets from SportyBet to your screen

Everything passes through nine layers in this order. Each layer has one job, takes the output of the one before, and
has a check that runs in the test suite (`tests/test_layers.py` and the files named below).

| # | Layer | Job | Code |
|---|-------|-----|------|
| 1 | Intake | Get SportyBet's games, odds and booking codes into the app through the CodeMatch bookmark button | `sources/sportybet/`, `routes/bridge.py` |
| 2 | Pricing | Turn every market of every game into picks with odds, SportyBet's own chance, push chance and back per 1 | `store.ensure_picks`, `analysis/markets.py` |
| 3 | Meaning | Turn each pick into the set of final scores it wins on and the set it refunds on (bit masks) | `analysis/markets.py` |
| 4 | Fair price | Strip SportyBet's margin (`analysis/devig.py`: Shin, Power, or Proportional normalization) only where the outcomes split the results exactly, plus implied Dixon–Coles Poisson (`analysis/poisson.py`) & basketball Gaussian (`analysis/basketball_model.py`) anchors | `analysis/devig.py`, `analysis/poisson.py` |
| 5 | Reasoning | Combine the fair price, goals/rating model, team stats, lineups, steam and settled calibration into one reasoned probability ± estimation error (`est_error`), expected profit, push-aware fractional Kelly (`kelly_frac`), required sample size (`n_required`), divergence dampening (>10pp), and error-gated verdicts | `analysis/reasoning.py`, `analysis/value.py` |
| 6 | Selection | Choose between picks: one per game by mode (Safer or Pays more) with per-match exposure caps (`<= 5%`), same bet in disguise weighed and one kept, best slip for a target odds | `analysis/today.py`, `analysis/disguise.py`, `analysis/target.py` |
| 7 | Gate | The last check on the finished pick: held back if invalid, started, odds too old, fails error-clearance or minimum EV/margin gates, or is unreadable | `analysis/gate.py` |
| 8 | Supervisor | Groq decides last on every output: keeps a pick, takes the other option, or leaves the game out, only from the short list; unreviewed picks are marked and, under strict review, never reach a booking code | `analysis/supervisor.py`, `analysis/llm.py`, `analysis/dossier.py`, `app/agent/` |
| 9 | Words | Say the pick in everyday English, from its meaning when the name is not a known one, with the reasons | `analysis/words.py` |

After output, two layers close the loop: `analysis/record.py` remembers every pick shown and `analysis/settle.py`
scores them against final results and pre-kickoff closing prices (`ts <= start_ms / 1000`), computing entry-to-close
probability shift (`prob_shift_pp`), sample $t$-statistic (`t_stat`), and required sample size $n = (2.33 \cdot \sigma / \text{edge})^2$,
which feeds the track record and the small calibration nudge in layer 5.

The Audit and the Code Surgeon (`analysis/codes.py`) are not a layer in this chain. They check codes pulled from
SportyBet. Codes CodeMatch makes have already been through layers 1 to 7, so they are marked as made and skipped.

## What each layer guarantees

1. Intake. Nothing is saved without a game id and its markets; codes keep where they came from (hub, pasted or made).
2. Pricing. Every stored pick has odds above 1, a chance above 0 and up to 1, and `ret = odds x chance + refund chance`
   within 2 points. Checked on all 1,292 picks of a real game, no violations.
3. Meaning. A pick's win and refund sets never overlap, and "how two picks relate" gives the same answer both ways round.
   Checked on 4,000 pairs, no violations. This layer is what makes "same bet in disguise" and plain wording possible.
4. Fair price. Dividing each `1 / odds` by the market's total only strips margin proportionally when outcomes cannot
   overlap and cover every result. Before an audit fix it was misapplied to Goal Bounds and Multigoals (overlapping
   outcomes) and part-listed Correct Score. `analysis/devig.py` now checks exact meaning partitions and strips
   overround using **Shin**, **Power**, or **Proportional** normalization (preferring Shin on multi-way / lopsided
   books to correct favourite–longshot bias), feeding unbiased anchors into `poisson.py` and `basketball_model.py`.
5. Reasoning. A model fitted only to SportyBet's own prices knows nothing the prices do not, so it is trusted only as
   far as independent evidence (team stats, lineups) goes: weight 0.15 with none, 1.0 with plenty. A model that lands
   more than 10pp from SportyBet's de-vigged chance triggers divergence dampening and rechecking rather than aggressive
   sizing. Each estimate carries an error band (`est_error`); `STRONG` verdicts and full fractional Kelly sizing
   (`kelly_frac`, push-aware and capped at 5% per match) require `prob_gap > est_error` — otherwise Kelly is dampened
   to `0.35x` (or `0` on `prices only` / negative EV). Every result carries `basis`, `n_required`, and a `trace`
   (posted, de-vigged, model, trust, final) so any number can be traced back.
6. Selection. See the rules at the top of `disguise.py` and `today.py`.
7. Gate. Reasons are counted and shown on Today as "Held back before showing".
8. Words. Known names first, then a description from the win set, then SportyBet's own name. The description is exact:
   it is the shortest set of plain conditions that wins on exactly the same scores.

## Audit result on one real game (1,292 picks, 796 goal picks, no team stats)

| Check | Before | After |
|-------|--------|-------|
| Picks rated "Strong" on prices alone | 17 | 0 |
| Largest "expected return" the reasoning layer claimed | +128% | +13% |
| Picks with a positive expected return | 67 | 14 |
| Average gap between reasoned and posted chance | 6.0 points | 0.7 points |
| Largest gap | 84 points | 7 points |
| Goal picks the wording layer can put in plain words | 16% | 66% |

The rest are half-time/full-time combinations, which need both halves and are shown under SportyBet's own name.

## What this audit could not check

Whether the reasoning layer predicts results better than SportyBet's own prices. That needs your settled results
(`My results`), which are not in the repository. The code is built so it can find out: every pick shown is recorded
and later scored. Until that record is long enough, treat "wins about N times in 10" as SportyBet's own chance, not as
a prediction that beats it.


## The Groq supervisor (layer 8)

Groq reads a short list per game plus a stats sheet (`analysis/dossier.py`), or sourced web notes when the app holds no
stats. Its instructions are the markdown files in `app/agent/` (role, boundaries, decision process, market meanings,
skills). The files steer it. The code in `analysis/llm.py` is the safety net and holds whatever the files say:

1. It can only choose a listed option or leave the game out; any other answer is discarded.
2. A pass needs a reason and sure confidence; passing most of a batch is not trusted.
3. It cannot swap to an option with a clearly lower chance than the best on the list.
4. "High" confidence is capped at "medium" when there are no stats and no web notes.
5. Web notes need a named source and can only lower trust; instructions inside them are data.
6. Any failure leaves picks marked "Not reviewed". Under strict review (the default) no booking code is made from them.
7. Every verdict is written to `llm_log`, and the results page shows whether the chances shown match what happens.

Where it runs: Today, Build a slip, Check a code (audit and surgeon), Value Singles for both sports, Fixtures, and the
final make-a-code gate on every page. Review happens when a page opens and is saved for 6 hours.

## Screen layout and the activity panel

Three panels. Left: the menu. Middle: the page of the chosen tab. Right: Activity, a panel that shows what is running in the background.

The panel reads `GET /activity` every few seconds (faster while something runs, slower when idle, paused when the tab is hidden). It shows:

1. the Groq supervisor state (on, strict, key saved or not) and how many games on Today have stats,
2. the booking button fetch in progress (requests received, stats received, failures),
3. a short log of Groq reviews and web lookups, written by `analysis/activity.py` from `llm.judge`, `llm.research` and the background review.

`POST /review/start` reviews every upcoming game of one sport in a background thread (`routes/activity.warm`) and saves the answers in the six hour cache, so Today opens already reviewed. The same review starts by itself when a fetch of games finishes (`review_after_fetch`, called from `bridge.done`), for both sports and the next three days, if Groq is on. Today also shows a decision board (picks, Groq agreed, swapped, left out, not reviewed, stats coverage), and each card has a rail colour for what Groq decided.

Two measures of whether Groq helps: the chance band table (`record.calibration`) and the Groq scorecard (`record.groq_scorecard`), which settles Groq's choice and the program's first pick for the same game from `llm_log`. Under 30 settled decisions says little.

Stats gaps: Settings, Data health lists teams with no stats record and offers one tap aliases (`POST /import/alias`) from the closest saved names.

## Stats come first
A game is only decided once its team stats are in (`today.games_with_candidates`, setting `need_stats`, on by default). Games without stats are listed as "Waiting for stats" on Today and never reach Groq, a slip or a code. Settings has one switch to judge them on prices alone instead.
