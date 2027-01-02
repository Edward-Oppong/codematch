# How a pick gets from SportyBet to your screen

The way of v63, in the order things happen. The program does the numbers, the AI chooses among them, and code checks the AI.

| Stage | Job | Code |
|---|---|---|
| 1 Leagues | the CodeMatch button lists every league SportyBet has now, new ones marked; the person ticks some | `fixtures.py`, `routes/bridge.py` |
| 2 Fetch | every market of every game in them, then team stats, then other bookmakers' prices | `routes/bridge.py`, `sources/`, `analysis/outside.py` |
| 3 Quant | what each bet wins on, its chance, what it costs per 100; the outside chance replaces SportyBet's where there is one | `analysis/markets.py`, `ranking.py`, `bet_types.py`, `outside.py` |
| 4 Short list | the best priced bet of every type in a game, inside the filters, at most 7 per 100 | `ranking.one_of_each_type`, `choice.py` |
| 5 Sheet | the bets in plain words, what the odds say about the game, stats, scorers, next game, and what is missing | `dossier.py`, `guide.py`, `goal_log.py`, `simple._facts` |
| 6 AI | Groq chooses one bet and a second, or leaves the game out; OpenRouter only at Groq's limit | `llm.py`, `review.py`, `app/agent/` |
| 7 Check | refuses a choice that is not on the list, a number that is not on the sheet, news and promises | `llm._clean`, `llm.unfounded`, `llm._trust_rules` |
| 8 Page | types of bet spread over the page, bets the outside price backs first, then the likeliest | `simple._varied`, `templates/simple/` |
| 9 Code | odds fetched again, moved ones swapped or left out, then the booking code | `bridge._code_round`, `supervisor.vet_selections` |
| 10 Results | scores, corners and cards settle every kept bet, by type and league | `settle.py`, `counts.py`, `record.py` |

The section below is older. Its layers 1 to 4, 7 and 8 still run; layers 5 and 6 (`reasoning.py`, `disguise.py`) now serve the page of one game and checking a code, not the picks page.

## What each layer guarantees

1. Intake. A game is saved only with a game id, at least one market and a kick-off time; the others are left out and the import message counts and names them. Every market carries the time its price was fetched (`_at`), and every pick carries that time (`picks.mkt_at`). A newer copy with fewer markets (a league fetch) refreshes the prices it has and keeps the other markets from the older copy, each with its own fetch time, so the gate (12 hours) judges every pick by its own age. Stats are linked to a game by its match id (the saved `stats_match_stats` answer gives both team ids); team names are only the fallback when that answer was never fetched. Saved stats older than the Settings limit (7 days by default) are ignored whole (form, lineups, table, season extras), and the game waits for a fresh fetch; the Games and Today pages say how old each game's stats are. Codes keep where they came from (hub, pasted or made).
2. Pricing. When SportyBet offers the same bet in two markets (Correct Score appears as market 45 and as market 41 from 0:0), the better price is kept; two different bets never share a label (a test guards this). Every stored pick has odds above 1, a chance above 0 and up to 1, and `ret = odds x chance + refund chance`
   within 2 points. Checked on all 1,292 picks of a real game, no violations.
3. Meaning. A pick's win and refund sets never overlap, and "how two picks relate" gives the same answer both ways round.
   Checked on 4,000 pairs, no violations. This layer is what makes "same bet in disguise" and plain wording possible.
4. Fair price. Dividing each `1 / odds` by the market's total only strips margin proportionally when outcomes cannot
   overlap and cover every result. Before an audit fix it was misapplied to Goal Bounds and Multigoals (overlapping
   outcomes) and part-listed Correct Score. `analysis/devig.py` now checks exact meaning partitions and strips
   overround using **Shin**, **Power**, or **Proportional** normalization (preferring Shin on multi-way / lopsided
   books to correct favourite–longshot bias), feeding unbiased anchors into `poisson.py` and `basketball_model.py`.
   Layer 4 audit fixes (`tests/test_fair_price_layer.py`): the Over 3.5 and Over 4.5 anchors were also reading combo and
   time window prices ("Combo: Home/Away & Over 3.5", goals up to minute 80), which pulled the goal fit away from 1X2
   and Over 2.5 (fit error 0.0106, now 0.0004). They now read only the full game total. Combos that mix full time with
   one half ("Double Chance & 1H BTTS") were priced on the full time grid, up to 26 points off the bookmaker; they are
   now left to the bookmaker's price. The test holds every goal pick within 6 points of the market.
5. Reasoning. Layer 5 audit fixes (`tests/test_reasoning_layer.py`): only what the stats move the model by now counts
   (the model's own misfit against the de-vigged price, up to 2.7 points, no longer leaks in as edge); the 10 point cap
   on how far stats may pull a chance from the market now also applies downwards; a long shot is never lifted above its
   own de-vigged price by the 0.5% floor (a 135.0 price at 0.13% looked like +67% value).
   A model fitted only to SportyBet's own prices knows nothing the prices do not, so it is trusted only as
   far as independent evidence (team stats, lineups) goes: weight 0.15 with none, 1.0 with plenty. A model that lands
   more than 10pp from SportyBet's de-vigged chance triggers divergence dampening and rechecking rather than aggressive
   sizing. Each estimate carries an error band (`est_error`); `STRONG` verdicts and full fractional Kelly sizing
   (`kelly_frac`, push-aware and capped at 5% per match) require `prob_gap > est_error` — otherwise Kelly is dampened
   to `0.35x` (or `0` on `prices only` / negative EV). Every result carries `basis`, `n_required`, and a `trace`
   (posted, de-vigged, model, trust, final) so any number can be traced back.
6. Selection. See the rules at the top of `disguise.py` and `today.py`. Audit (`tests/test_selection_layer.py`): the odds
   search matches brute force on 120 random slips; a Safer pick needs both SportyBet's chance and the engine's adjusted
   chance at 70% or more; identical bets keep the best price in either mode.
7. Gate. Reasons are counted and shown on Today as "Held back before showing". Audit (`tests/test_layers.py`): games
   starting within 10 minutes are held (was 2); a price whose odds x chance (plus refund chance) is above 1.10 is held as
   invalid, since real prices return 0.80 to 0.99 of a stake (the real fixture's highest is 0.993).
8. Words. Audit (`tests/test_words_layer.py`): wording for 1X2, double chance, draw no bet, BTTS and totals is checked against
   the scoreline rules; counts read "1 goal" not "1 goals"; whole lines say "stake back if exactly N"; team names are
   swapped only as whole words. Known names first, then a description from the win set, then SportyBet's own name. The description is exact:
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

Audit (`tests/test_groq_judge.py`): a reply with no `choice` field used to count as a pass and could drop a ticked pick;
only an explicit null is a pass now, and anything else unreadable leaves the rules to choose. Cached answers are kept
per task, so a slip check and a pick choice never share one. The rest held: a choice outside the options is refused,
swaps to a clearly lower chance are undone, a pass needs a reason and confidence above low, most of a batch passed is
not trusted, and reasons are escaped on every page.

Groq reads a short list per game plus a stats sheet (`analysis/dossier.py`). Its instructions are the markdown files in `app/agent/` (role, boundaries, decision process, market meanings). The files steer it. The code in `analysis/llm.py` is the safety net and holds whatever the files say:

1. It can only choose a listed option or leave the game out; any other answer is discarded.
2. A pass needs a stated reason and a confidence level; passing most of a batch is not trusted.
3. It cannot swap to an option with a clearly lower chance than the best on the list.
4. "High" confidence is capped at "medium" when there are no stats.
5. A reason must stand on the sheet: numbers from elsewhere, news and promises are refused (see v59 below).
6. Any failure leaves picks marked "Not reviewed". Under strict review (the default) no booking code is made from them.
7. Every verdict is written to `llm_log`, and the results page shows whether the chances shown match what happens.

Where it runs: Today, Build a slip, Check a code (audit and surgeon), Value Singles for both sports, Fixtures, and the
final make-a-code gate on every page. Review happens when a page opens and is saved for 6 hours. Groq calls go one at a time per model, in batches of 4 games. When Groq says the free limit is used up, the app rests until the time Groq names (`llm._pause`), leaves the other games undecided meanwhile (or asks the stand in) and says so on the page and in the Activity panel.

## Screen layout and the activity panel

Three panels. Left: the menu. Middle: the page of the chosen tab. Right: Activity, a panel that shows what is running in the background.

The panel reads `GET /activity` every few seconds (faster while something runs, slower when idle, paused when the tab is hidden). It shows:

1. the Groq supervisor state (on, strict, key saved or not) and how many games on Today have stats,
2. the booking button fetch in progress (requests received, stats received, failures),
3. a short log of Groq reviews, written by `analysis/activity.py` from `llm.judge` and the background review.

`POST /review/start` reviews every upcoming game of one sport in a background thread (`routes/activity.warm`) and saves the answers in the six hour cache, so Today opens already reviewed. The same review starts by itself when a fetch of games finishes (`review_after_fetch`, called from `bridge.done`), for both sports and the next three days, if Groq is on. Today also shows a decision board (picks, Groq agreed, swapped, left out, not reviewed, stats coverage), and each card has a rail colour for what Groq decided.

Two measures of whether Groq helps: the chance band table (`record.calibration`) and the Groq scorecard (`record.groq_scorecard`), which settles Groq's choice and the program's first pick for the same game from `llm_log`. Under 30 settled decisions says little.

Stats gaps: Settings, Data health lists teams with no stats record and offers one tap aliases (`POST /import/alias`) from the closest saved names.

## Stats come first
A game is only decided once its team stats are in (`today.games_with_candidates`, setting `need_stats`, on by default). Games without stats are listed as "Waiting for stats" on Today and never reach Groq, a slip or a code. Settings has one switch to judge them on prices alone instead.

## One decision per game
The system decides. It never shows two different odds for one game and asks the person to choose.
For each game the program draws up a short list (`today.shortlist`: the best option in the mode's band and near rivals). Groq takes one of them or leaves the game out (`supervisor`, `llm.judge`). If Groq takes a different option than the program ranked first, that is a swap and it is applied, not offered: the card shows only the chosen pick, with "Groq took this one". Without Groq, or when Groq is resting, the program's first option stands and is marked "Not reviewed". The card never carries an "other mode" alternative.
The one place that still shows swaps for a person to accept is Check a code (audit) and Batch Surgeon, because those work on codes pulled from SportyBet, where the person decides later whether to rebuild the code. Their swaps are suggestions on an existing code, not a second pick for a new one.

## Games that could not be reviewed
A game is unreviewed when Groq is off, has no key, is resting after its free limit, left the game out of a bad batch, or failed. Unreviewed picks are shown as "Not reviewed", never as approved, and strict review blocks making codes from them.
Solution: when the rest ends the review starts again by itself (`routes/activity._resume_after_rest`, flag `groq_retry_pending`, checked each time the panel asks for the feed). Games are reviewed soonest kickoff first, answers are cached for 6 hours, so a game is never asked twice. A review also waits until the game's stats are in.

## Today and the full market list
Today is the decision page: one pick per game, after stats, rules and Groq, with the stake figures on the card, ready to tick and make a code.
Value Singles (`/leagues/singles`, `/basketball/singles`) is the same engine shown as a full list: every market on every game, ranked by edge, with the stake sizing table. It is no longer a menu item. It is reached from a link on Today ("Every market") and the menu marks Today as active there. It uses the same stats rule and the same supervisor, so it never shows a game whose stats are missing.

## Stats pass
SportyBet's stats service needs a pass that only a match's Statistics tab gives. The app keeps the pass it sees (`bridge._save_sr_token`) and shows it in the Activity panel. With a pass, a league fetch queues the stats of every team in the same trip. Without one the stats are kept as pending and fetched on the next click from a Statistics tab. "Get stats for these games" (`POST /bridge/stats-queue`) queues the stats for every upcoming game in one job.

## The stand in (OpenRouter)

One AI decides each game: Groq. When it is at its limit or does not answer, `council.alone` asks the first free OpenRouter model named in Settings, and the
second one when the first gives nothing usable. It reads the same sheet and passes the same checker, and the card names it. There is no voting. OpenRouter's
free models are capped per account at 50 requests a day, so the app stops at 45. The key is `OPENROUTER_API_KEY` in `.env` or Settings, never in code.

## Fixtures first, then stats

A league or game fetch brings fixtures only; it queues no stats (`_sr_add_for_event` returns nothing unless the job has
`with_stats`). When it finishes, the page opens Games, where the person ticks the fixtures they want. The ticked games go to
`/bridge/stats-games`, which asks Sportradar for each match first and then, from the match answer, the teams, head to head,
lineups and table. When the stats are in, the page opens Today, where the AI decides.

## Stopping a fetch

A fetch ends when it finishes, when Reset fetch is pressed, when a newer fetch replaces it, or when the app is
restarted with `run.py` (`bridge.start_clean`). A SportyBet tab that is still sending answers for an ended fetch is
ignored: nothing is saved and it is given no further requests. Saved games, stats and results are never touched.
Under gunicorn the start does not clear anything, because workers restart by themselves; use Reset fetch there.

## The way through the app

Value Singles (`simple.today_page`, address `/quick`) is one page with three steps: get the games, choose the leagues, picks. The
step to do next is open (`step`, from `_flow`), the others show one line. A games fetch ends on step 2 and a stats fetch on
step 3 (`redirect_to` in `bridge.status`). `bridge.stats_games` opens the match page of a ticked game when there is no
stats pass, so one click on its Statistics tab gives the pass and the stats. If that click came too early, the page
keeps watching, and the next click is followed through `after`.

The third step has the filters of the old Value Singles page (`analysis/choice.py`). The filters are the law: `choice.options`
gives each game's options inside them, best first, and that short list is all the supervisors see. They keep the first
option, swap it for another one on the list, or leave the game out. In the "Best value" order a swap that gives away more
than 3 points of price is refused in code (`llm._trust_rules`). `total odds` ticks the likeliest set of the final picks that
reaches the odds asked for. Only markets a final score can settle enter the track record (`choice.SETTLED`).

## Odds first (v50)

SportyBet's odds already carry form, injuries and results, so the odds with their margin taken out are the guide to the
chance. Team stats are an optional extra (`stats_first` in the settings makes them required again). The normal order is the
highest chance inside the filters (`choice.options`, mode "safe"). With total odds asked for, `choice.plan` searches every
option of every game for the likeliest set that reaches them. Options that cost 4 to 8 per 100 staked are used only when
nothing cheaper fits, and the card says so. A stake is still never suggested from odds alone.

From odds alone the chance is the lower of our reading and the one SportyBet states, so searching for the highest chance
cannot pick our own misfit. A combination shows what it costs, the margins multiplied. Proof (`record.proof`) is a test
against luck (t of 2.33): 50 closing prices, taken in the 3 hours before kick-off, or 100 finished strong picks. A higher price
than the final one is not enough: the pick must be worth more than its stake at the final chance.

## The right team, the right side (v52)
Checked on real answers (`tests/test_right_teams.py`, fixtures `nba_clippers_memphis` and `coventry_chelsea_stats`).
Team stats are asked for with the club number (`uid`), which is the number in SportyBet's own team id, never with `_id`
(`parser._team_number`). An answer about another team is left out by the importer (`_sportybet_teams`, `_wrong_team`). Away results
are read from the away side. A match with no score is not 0:0. Head to head comes from `stats_team_versusrecent`, and only
meetings of the last two years count (`features.H2H_DAYS`). The league table comes from `stats_season_tables`; the NBA's has no
points difference, so basketball uses the season's points scored and allowed. A database from an older version has its
team stats cleared once at the first start (`db._clear_wrong_team_stats`); games, codes, bets and results stay.
A basketball market counts as points only when its name holds nothing but words about the score (`basketball._on_the_score`), so
player bets, 3 pointers or free throws never pass for the game's total. The share of points in each half and quarter is read from
its own lines (`basketball_model._period_shares`).

## The calendar (v53, v54)
Value Singles starts from SportyBet's own list of upcoming games (`fixtures.py`, table `fixtures`), not from league fetches.
1. `POST /bridge/calendar` asks for page 1 of `pcUpcomingEvents`, 100 games with one market each. `_follow_calendar` reads SportyBet's
   total and asks for the other pages in the same trip. `fixtures.progress` compares the games saved with that total; the page names
   what is missing, and an incomplete fetch deletes nothing.
2. The page groups the games by day and league. Listed games carry no odds and live outside `events`, so they can never be a pick.
   Simulated leagues are left out. Started games drop off.
3. `POST /bridge/fetch-leagues` (v54, replaces ticking single games) takes typed dates (`dates.py`, 27/12/2026) and ticked leagues, and fetches
   every game of theirs on those days, 200 at a time.
4. As each game arrives, `price.worth_a_look` checks its prices. A game whose cheapest option costs more than 5 per 100 staked is
   marked `no_price:<match>` and gets no stats request. The others start with `match_info`, which names both teams, the season and what
   Sportradar covers; `_queue_from_teams` then asks only for the stats that are covered and missing or a day old.
`events.full_at` records when a game's own page (every market) was last fetched. A page with under 60% of the markets the calendar
counted (`store.FULL_SHARE`) is not called full.
The league pages use the same path (`bridge.whole_games`): their lists are followed by every market of the games of the next 7 days, the price
check and the stats. Only a game whose own page was fetched counts as ready. A click with an old bookmark is recorded (`old_button`) and named.

## Codes and the supervisor (v55)
A pick a supervisor kept on a page is remembered for 6 hours (`supervisor.remember_approved`), so making a code from it asks nothing again,
unless its odds moved by more than 5%. `vet_selections` still runs on every code and asks about every other pick. With strict review on and Groq
at its limit, unchecked picks stay out of codes and the message says until when.

## The stats pass (button v8)
The button finds the pass in the page's own Sportradar requests. On a match page without one, it opens the stats itself (the chart icon beside
"Change match", or the Stats tab) and waits up to 25 seconds while the markets come in. The app keeps the pass until its own end time,
with the address it came from (`sr_token.base`; only Sportradar's two addresses are accepted), and the button sends every stats request to
that address. A refused pass is dropped (`/bridge/import?badpass=1`) and the button gets a new one if it is on a match page.
`store.save_event` takes the write turn first (`BEGIN IMMEDIATE`): four games are saved at once, and a late write used to fail as "locked".

## Ranked by cost (v58)
`analysis/ranking.py` finds the picks. A backtest on 27,744 football games and 8,083 NBA games (28 Dec 2026) found that Elo, form and shots add nothing to
the odds, and that a game's cheapest option loses less the lower its cost. So picks come from the odds alone:
    cost = 100 x (1 - odds x chance - chance of a refund)
1. `ranking.games` prices every open bet of every game whose own page was fetched. Nothing waits for stats, stats never move a chance or remove a bet.
2. `ranking.shortlist` gives the supervisor up to 5 different bets of a game within 1 per 100 of its cheapest. Of one bet sold under several names only the
   best paid copy is there, because it is the cheapest.
3. `ranking.plan` puts the best priced games first, 20 at a time. No bet is refused for its cost; the card shows it.
Stats are still fetched: every stat for games with a bet at 3 or less, `CORE_STATS` up to 5, none above (`bridge._worth_asking`). They are for the supervisor.
The Markets page (`/markets`) lists every kind of market from `market_kinds`, a table filled when a game is saved. Bets the app has no wording for, player
markets among them, are read straight from the game (`ranking.raw_options`) with SportyBet's own chance and names; `store.find_picks` knows them too, so they
are vetted and go into codes like any other. `ranking.swap_copies` (Markets) and `ranking.better_copy` (Check a code) replace a bet by the same bet at better
odds: same winning and refund scores and the same stated chance. Player bets have no scores to compare, so they are never swapped.
The AI reads no news and does no web lookups: news reaches the app through the odds, which are fetched again before a code is made.

## The AI is the final decider (v59)
Order of work for a game: price every bet, take up to 5 within 1 per 100 of the cheapest, write one sheet, let the AI choose one or leave the game out.
The sheet (`routes/simple._facts`) holds four things:
1. each bet in words with its odds, chance, fair odds and cost, and the chance of a refund where there is one;
2. `wins_when` and `together` (`analysis/guide.py`). A bet the app can read into scores is explained from those scores. Any other bet carries SportyBet's own
   rule for that market, saved with the game (`market_rules`). `together` says which bets are safe whenever another wins and which can never both win;
3. `odds_say` (`dossier.picture`): what the odds of the whole game add up to, such as win chances, expected goals or points and the likeliest scores;
4. `stats` (`dossier.build`): results, table, scoring home and away, halves, quarters, corners, cards, strength (`analysis/strength.py`, an Elo rating from the
   season's results), rest days and meetings, plus a list of what is missing.
The checker (`llm.unfounded`, `llm._trust_rules`) throws an answer out when its reason uses a number that is not on the sheet, speaks of news, or promises a
win. The game is then asked again; a second answer that fails keeps the system's first pick, and says so. A game without stats is never left out.
`routes/simple.decide` puts the next best games in place of ones left out, up to 10. `llm_log` keeps the odds and chance of the system's first pick and of the
AI's choice, and My results shows what 100 staked gave back for each (`record.groq_scorecard`).
Groq's free plan for `openai/gpt-oss-120b` allows 8,000 tokens a minute, so a request holds 4 games (`llm.BATCH`) and 20 games take a few minutes. A model
Groq has retired is replaced by its successor (`llm.RETIRED`).

A database saved by an older version gets the tables that came later when it is opened (`db._add_missing`, `tests/test_older_data.py`).

## One click a session, and odds checked before the code (v60)
1. `simple._setup` shows a card on Value Singles until the bookmark has worked once and a Groq key is saved or put off.
2. Leagues are not remembered (see v63). Only the days of the last fetch are kept (`last_days`).
3. The button (v10) stays on the SportyBet tab. It asks `GET /bridge/wait`, held open 10 seconds because Chrome slows timers in a hidden tab, not answers. A waiting
   fetch is only offered there; `POST /bridge/take` takes it, so a tab that was just closed loses nothing. `listening()` tells the page whether a new tab is needed.
   Stats need a pass, or the open tab to be on a match page.
4. A booking code is a fetch in two rounds as well (`_code_round`). The games are fetched again first. Odds that moved up to 5% go on. A bigger move, or a bet that is
   gone, is replaced by the game's next best bet that wins at most 10 points less often (`SWAP_CHANCE`), chosen by the AI. With none, the pick is left out. The
   page says what was swapped or left out. An old bookmark knows one round only: its codes are made at once and checked after, as before.
5. Each code made is kept with its picks (`made_code:<code>`), for the results line of part 3.
6. The picks page has one odds range and "Wins at least" (`choice.simple`); filters saved by older versions no longer count. While the AI works the page reads
   itself again and shows each batch, with the ticks kept. There is one code button, in the bar at the bottom.

## Every bet counts, chance first (v61)
Cheapest first over all bets gave the same bet in every game, because SportyBet takes its smallest cut on the same few markets.
1. `analysis/bet_types.py` sorts every kind of market into a type (who wins, goals, one half, corners, cards, team stats, combo, players and so on) and keeps the
   best priced bets of each type when a game is saved (`type_bets`). Odd or even bets are left out: nothing speaks for either side.
2. `ranking.one_of_each_type` gives the AI one bet of every type inside the filters. The page starts at bets that win 6 times in 10. Cost is a limit: a type whose
   best bet costs over 7 per 100 sits out, unless nothing in the game is cheaper. The page shows the likeliest first.
3. The AI chooses the type that suits the game. A choice that costs over 2 per 100 more than the game's cheapest needs a number from the stats or from what the odds
   say (`llm._trust_rules`), or it is asked again.
4. `bet_types.spread`: from 8 picks on, once a quarter of them are of one type, later games take the AI's second choice (without the AI: another bet close in price).
5. `type_log` keeps one bet of each type for every fetched game, shown or not. `record.by_type` settles them on My results. A final score settles who wins, goals,
   halves and points; the other types wait until their own results are fetched. This is the history a model of our own could learn from later.
Requests hold 3 games now (`llm.BATCH`), because the sheet of a game grew to about 1,100 tokens.

## Outside prices and our own facts (v62)

The app only uses sources it can fetch by itself. None of them can add a pick; they change what is known about a bet.

| Source | Code | What it gives |
|---|---|---|
| The Odds API (free key, Settings or `ODDS_API_KEY`) | `analysis/outside.py` | what other bookmakers say a bet is worth |
| football-data.co.uk (no key) | `analysis/counts.py` | corners and cards of finished games, 18 European divisions |
| SportyBet's stats service (already used) | `analysis/goal_log.py` | who scored and when, half time and final scores |
| SportyBet's calendar (already fetched) | `goal_log.next_game` | a next match within four days |

1. `bridge.done` calls `outside.fetch` before the AI reviews. One request a league: who wins, totals, handicap, 3 credits. A league is kept 6 hours, about 18 credits
   go in a day, and 10 are always left. A failure is told on the Activity panel and stops nothing.
2. The bookmaker's cut is taken out of Pinnacle's odds (power method), else out of at least 4 others, averaged. A game must match on both teams and the
   kick-off within 90 minutes. Prices older than 12 hours, or more than 15 points away from SportyBet's own chance, are not used.
3. `outside.apply` runs in `ranking.games`, so every page sees the same chance and cost. Within a type of bet, one the outside price backs (2% too little at most)
   goes first, then bets without an outside price, then those that pay too little. The pages sort the same way.
4. Covered: 1X2, double chance, draw no bet, half and whole goal totals, half and whole Asian handicaps; basketball winner, total and handicap. Everything
   else says "No outside price for this bet."
5. The backtest behind it: 48,018 games, 1X2 only. Bets over 5% below the outside price gave back about 90 per 100, bets about level gave back about 100. No profit was proven.
6. `outside_gap` keeps how SportyBet pays by league and type, shown on My results.
7. Corner bets settle from `match_counts`. Card bets with a red card in the game stay open, because the rules count it as one or two.

## Fresh leagues, and a quicker app (v63)

1. New tournaments start all the time, so no league is kept or ticked for the person. A list older than an hour (`fixtures.LIST_FRESH`) is hidden and "Get today's leagues" is
   the only way on. `fixtures._note_new` compares each complete list with every league seen before and marks the new ones.
2. A game's file is kept squeezed (`db.pack`), about a tenth of its 1.7 MB. `db.squeeze` does the same to games of older versions, in the background after a start.
3. The picks page reads only bets near the filters (`bet_types.load(near=...)`), looks up moved odds only for the games it shows, and works out the wording of a bet once.
   Measured on 200 full games: 1.8 s a page before, 0.6 s after, 481 MB before, 173 MB after.
4. The AI's own time is Groq's free limit, 8,000 tokens a minute. Nothing in the app can shorten that; picks appear batch by batch.

## The free limits are spent on decisions (v64)

A replay of one page of 20 games against stand ins with Groq's real limit a minute (every fourth answer quoting a wrong number): v63 decided 14 games with 3 Groq and
14 OpenRouter requests, or 4 games with 6 and 12 when the OpenRouter models could not follow the format. v64 decides all 20 with 7 and 0.

1. Groq's limit a minute is sat out. The stand in is asked only when Groq is out for over 3 minutes (`review.STAND_IN_AFTER`) or does not work, and once a review.
2. An answer the checker refuses is settled at once (`llm.settle`) and kept, never asked again. A wrong number: the AI's choice stands, without its reason. News, a promise or
   too dear: the system's first pick stays. In a check of a slip or a code a refused answer still approves nothing.
3. A decision holds after a refresh while the same bet is on the list, its odds moved under 5%, no stats came in and the outside price did not turn bad (`review._still`).
4. After a rest only the page left unfinished is taken up again (`review_left`), not every game of both sports.
5. An OpenRouter model that gives no usable answer twice in a day rests until tomorrow or "Save and test" (`council.GIVE_UP`).
6. Groq's "could not make valid JSON" error carries the answer; it is read. `llm.tally` counts requests, tokens and decided games, shown in Settings.

## Codes, target odds, and a list that holds still (v65)

1. Codes is one page (`routes/slips.py`). `POST /slips/fetch` asks the Code Hub for the number of codes the person wrote, an even share of total odds under 10, 10 to 100 and over 100
   (or only the odds he names), or takes pasted codes. In the second round `slips.chosen` keeps that number and asks for their games, 100 at most, the most shared first.
2. `shared.compare` gives each game in two or more codes: the safest pick any code made, the common ground, the most picked. The last one shows what people like and changes no chance.
3. `shared.repair` fixes a code: a pick costing over 5 per 100 is swapped inside its game or taken out. "Raise the chance" or "Keep the odds close". Never a swap to the other team.
4. The older code pages (`codes.index`, hub, fixtures, batch surgeon, review, combo) redirect here in the app (`slips.one_place`). Opening any of these pages asks the AI nothing.
5. Parlay Builder (`simple.parlay`): total odds in, games and bets of any type out, likeliest way first, with the other numbers of picks beside it. A game the AI leaves out is replaced.
6. One review a sport. A new list (other filter, days or number) stops the old one between two questions (`activity.Superseded`); decisions made are kept. A page asks for the count
   of its own list only (`/review/status?job=`).
7. After a refresh a decided game keeps its place and its bet while the odds moved under 5%, it fits the filter and its best price is not over 2 per 100 dearer than the page's last
   (`simple._steady`). Decisions are held per filter (`slot`).

## Odds as one number, and 9 and 10 times in 10 (v66)

1. The odds filter is a range or one number (`how=one&at=1.5`). One number takes in 2% either way, at least 0.02 (`choice.around`), because a game rarely has a bet at exactly 1.50.
2. "Wins at least" goes to 9 (90%) and 10 (95%). Such bets pay about 1.01 to 1.10, so `bet_types.EDGES` now starts at 1.01 and `bet_types.refill` works out the coming games of an
   older version once, in the background after a start.
3. When wins and odds cannot both be had, the lowest odds give way for 9 and 10 in 10 (to 1.05 and 1.02), and `choice.note` says so on the page. For one number the wins give way.

## My results, pick by pick (v67)

1. Every pick shown is kept in `shown_picks`, of every type (before v67 only the ones a score can settle). `record.outcomes` is the one place that says how a pick ended: his own
   mark (`shown_marks`), the score, then corners and cards. `record.picks` lists them by day.
2. An address only a button may use, opened or refreshed by hand, leads to the page of that button (`pressed_only` in `app/__init__.py`). Recording a bet redirects, so a refresh
   cannot record it twice.

## Check results (v68)

1. `/slips/results` (`routes/slips.py`, `analysis/check.py`) takes booking codes, match numbers and links of match pages, up to 50, and says for each pick: won, lost, stake back, playing, not started, no score yet, or You say.
2. Picks of a code come from what CodeMatch saved (`selections`, or the blob `made_code:CODE` for a code it made). Only a code it never saw is asked from SportyBet, first; then the games that are over (2.5 hours after kick-off) and have no score. When nothing is missing, `POST /slips/check` answers `{go}` and no fetch is made.
3. A code SportyBet does not send is said to be not known. It is never shown as lost.
4. It settles with `settle.leg_status` and `counts.status`, the same rules as My results. A check never starts an AI review.

## No number of games (v69)

1. There is no "Games to look at" and no page size. Every game with a good bet goes to the AI, the best priced first. A game the AI leaves out is not replaced.
2. A good bet is inside the person's filters and costs at most 7 per 100 (`bet_types.CEILING`). A game whose every bet costs more is left out and counted on the page (`ranking.plan` with `good`). This replaces the older rule that a page is never empty. The Markets page keeps no ceiling, because there the person names the market.
3. The AI decides about 5 games a minute and about 130 a day on Groq's free limit. What the day does not cover stays undecided, is said so, and is taken up again when the limit is over.

## One bet per game (v70)

Nothing is filtered unless he chooses it himself. `choice.AUTO` holds the same three rules for every game: odds of at least 1.10, wins at least 6 times in 10,
costs at most 7 per 100 (`bet_types.CEILING`). "My own choice" (odds, wins) stands in the address only and is never saved; it beats the rules, the AI is told of it
(`asked_for`), dear bets are then shown and marked, and `shown_picks.own` keeps those picks apart.

The AI gets the best bet of every type in an order that says nothing (`llm._order`, `llm.read_answer`), so it cannot lean on the system's first pick. An answer
that could not be used is logged with task `unused` and does not count as agreeing. `league.about` adds what SportyBet keeps in the league and how many goals or
points are usual there; our own record in a league is only sent from 100 settled picks on.

`fixtures.cut` reads SportyBet's cut on who wins from the calendar's odds. Leagues up to 6 per 100 are a good price and ticked by the page, up to 8 fair, above that
expensive. "Next 3 hours" (`bridge._fetch_soon`, `simple.soon_window`) takes only well priced leagues.

The list has pages of 50. One press makes one code of at most 50 picks; nothing is split. The Leagues and Games lists lead to Value Singles (`simple.one_list`);
the page of one match stays. How far a fetch is stands in the Activity panel only.

## Results, codes and Rollover (v71)

`analysis/course.py` settles bets that hang on how a game went (leads, goals in a row, early goals, all quarters, overtime): first what the score proves, then quarters
or the goal log. What it cannot prove stays with the person. Types no score can settle (`bet_types.UNSEEN`) are only offered when he asks for them.

My codes (`my_codes`, `check.mine`) holds codes made here and pasted ones; Copy marks one as used. The score of a game being played is kept as `live:<match>` for a few
hours and never counts as a result. `store.tidy` runs once a day (`activity._tidy_daily`): it takes markets, odds and finished codes away and keeps scores, the record
of picks and how fetched codes ended.

`shared.repair` (aim chance): over 5 per 100 or under 8 in 10 is weak, swapped for a strong bet of the same game or taken out, then the weakest go until the code wins 1 in
10. `slips.suggested` puts the ten best on top, `slips.best_of_all` makes one slip from picks that stand in several codes, and `/slips/review` puts weak picks to the AI
three at a time, each pick once, at most LOOKS in six hours. Only games that two or more codes share are fetched; `/slips/prepare` brings the rest of one code.

`analysis/rollover.py`: a start amount and either a target with 1 to 30 days or the total odds of every day. `options` shows each number of days with its chance, `need`
works out the odds of the next day again after every win, and `routes/rollover.slip_of_the_day` finds that slip
(`build`: two or more games, every pick wins 9 times in 10, football and basketball mixed, never looked for before its day; up to three plans run beside each other on different games; one press takes it and makes its code, `code_made` keeps the code with the picks really in it; total odds a little under or over what the day needs) and has the AI check it. One slip a day, the first plan is
practice, stop is the first choice after a win, a loss ends it.

## Every page gets its own games (v90)

`/bridge/best-games` (box `simple/_best_games.html` on Value Singles, Markets and the Parlay Builder): first the newest list of football, basketball or both, then `_day_round` takes the games of the leagues with the lowest cut on who wins
(good, then fair), at most `PAGE_GAMES`. Two sports take turns (`_share`). Nobody ticks a league. The chosen leagues are kept in the setting `best_leagues` and named on the page. The AI decides on games and bets, not on leagues. Rollover
uses the same round for a day.

## The games in Activity (v89)

Each question to Groq or the stand in logs its games (`activity.games`, JSON): first "the AI is looking at it now", then the bet it took, left out with the reason, or no usable answer. A running list says how many are decided and stands on top.

## At most 50 games in a slip (v88)

`simple._reach` takes the likeliest way to the total odds, however many picks that is, up to `CODE_PICKS` (50, what fits in one booking code). When the likeliest way is longer, `target.best_by_legs` finds the likeliest way with at most
50; when there is none, picks that win 6 in 10 are allowed, and after that the page says what these games can reach.

## Where every game went (v87)

The line `#where-games` on Value Singles and Markets counts every game with a good bet: picks, left out by the AI, still being checked. The whole `#pick-wait` box is replaced with the lists, so its numbers never lag. After "Tick all" the picks
that come in later are ticked too (`form.dataset.all` holds the tab), up to 50, until he ticks or unticks one himself.

## A blend of 80s and 90s (v86)

`choice.blend`: about half of the games (by their number, so a game never changes sides) offer bets that win over 90% at odds from 1.05, the others bets that win 80 to 90% at odds from 1.10. Used by Value Singles and Markets when he
chose nothing himself. In the Parlay Builder `_mixed` takes about a third of the slip's odds from the 90s, as long as the slip keeps at least 0.9 of its chance.

## Every type of bet (v85)

Value Singles and Markets let every type compete under the same rules: who wins, goals, goals of one team, halves, corners, cards, combos, players, team stats and bets by the minute. The AI sees the best priced bet of each type. Slips
the app follows by itself (Parlay Builder, Rollover, fixed codes) leave out the types no score settles (`bet_types.UNSEEN`).

## The order of a long list, and stats for Rollover (v84)

Value Singles is sorted by chance over the whole list before it is cut into tabs of 50. A Rollover slip is built from games whose team stats are saved first, and says per pick whether the AI read stats; `/bridge/rollover-day` asks for
the stats of every game of the day, and `/bridge/stats-games` with `plan` fills in the rest.

## Picks win at least 8 times in 10 (v83)

`choice.AUTO` asks for 80%. The Parlay Builder and Rollover go down to `choice.WIDER` (60%) only when the total odds can't be reached without it. Cards say how many of 100 such bets win and lose, never a rounded "times in 10".

## The days of a Rollover (v82)

A won day opens the next one. `/bridge/rollover-day` is one press in two rounds: the newest football and basketball lists, then every bet of at most 60 best priced games of that day (`_day_round`). A plan can be
deleted; its decided days stay in the count of all plans (`gone`).

## When no score comes (v81)

A pick without a score, or one a score can't settle, has Won, Lost and Stake back on My results, Check results and Rollover. `check.mark` says it once for the same pick in all his codes, and a Rollover day follows what was
said about its code.

## One code: the report and the two fixes (v78)

`/slips?view=each` shows every code as it was given (`shared.report`): games, bets, odds, chances, cost. Pasted codes land there. Two fixes: `repair` (the AI decides on each pick) and `to_odds` (`/slips/fix?goal=`), the
likeliest way to the wanted total odds from the code's own games, every pick approved by the AI. `_text` is the review in plain text, to send to someone. `weak.explain` says why a pick is weak or badly priced, from the saved odds and stats, without the AI.

## The AI is the last layer (v77)

The AI works by itself for the page that is opened and goes on to its end whatever page is open then; a page that is not opened asks it nothing. Big lists: `activity.request_review`.
One slip or a few codes: `activity.work_on` (one thread a name), and the page waits with `_ai_work.html`.
Nothing is offered for a booking code unless the AI approved it or swapped it in: Rollover (`ready_slip`), Parlay Builder (`_checked`), Codes (`shared.unseen`, `checked_rows`), One bet, find the games (`checked_rows`).
A refusal stands even when its reason is weak (`llm.settle`). `codes.make_code` refuses when the AI is off, and `supervisor.vet_selections` drops what it could not see.
