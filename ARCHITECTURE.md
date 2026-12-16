# How a pick gets from SportyBet to your screen

Everything passes through eight layers in this order. Each layer has one job, takes the output of the one before, and
has a check that runs in the test suite (`tests/test_layers.py` and the files named below).

| # | Layer | Job | Code |
|---|-------|-----|------|
| 1 | Intake | Get SportyBet's games, odds and booking codes into the app through the CodeMatch bookmark button | `sources/sportybet/`, `routes/bridge.py` |
| 2 | Pricing | Turn every market of every game into picks with odds, SportyBet's own chance, push chance and back per 1 | `store.ensure_picks`, `analysis/markets.py` |
| 3 | Meaning | Turn each pick into the set of final scores it wins on and the set it refunds on (bit masks) | `analysis/markets.py` |
| 4 | Fair price | Strip SportyBet's margin to get a fair chance, only where the outcomes split the results exactly | `analysis/poisson.py` |
| 5 | Reasoning | Combine the fair price, a goals model, team stats, lineups, steam and your settled results into one chance, an expected return, a verdict and the reasons | `analysis/reasoning.py` |
| 6 | Selection | Choose between picks: one per game by mode (Safer or Pays more), same bet in disguise weighed and one kept, best slip for a target odds | `analysis/today.py`, `analysis/disguise.py`, `analysis/target.py` |
| 7 | Gate | The last check on the finished pick: held back if invalid, started, odds too old, rated risky or unreadable | `analysis/gate.py` |
| 8 | Words | Say the pick in everyday English, from its meaning when the name is not a known one, with the reasons | `analysis/words.py` |

After output, two layers close the loop: `analysis/record.py` remembers every pick shown and `analysis/settle.py`
scores them against final results, which feeds the track record and the small calibration nudge in layer 5.

The Audit and the Code Surgeon (`analysis/codes.py`) are not a layer in this chain. They check codes pulled from
SportyBet. Codes CodeMatch makes have already been through layers 1 to 7, so they are marked as made and skipped.

## What each layer guarantees

1. Intake. Nothing is saved without a game id and its markets; codes keep where they came from (hub, pasted or made).
2. Pricing. Every stored pick has odds above 1, a chance above 0 and up to 1, and `ret = odds x chance + refund chance`
   within 2 points. Checked on all 1,292 picks of a real game, no violations.
3. Meaning. A pick's win and refund sets never overlap, and "how two picks relate" gives the same answer both ways round.
   Checked on 4,000 pairs, no violations. This layer is what makes "same bet in disguise" and plain wording possible.
4. Fair price. Dividing each 1 / odds by the market's total only strips margin when the outcomes cannot overlap and
   cover every result. Before this audit it was applied to Goal Bounds and Multigoals (outcomes overlap), where a pick
   that wins 93% of the time was given a "fair" 10%, and to Correct Score (part-listed). Now it checks the meaning first.
5. Reasoning. A model fitted only to SportyBet's own prices knows nothing the prices do not, so it is trusted only as
   far as independent evidence (team stats, lineups) goes: weight 0.15 with none, 1.0 with plenty. A model that lands
   10 points (or 1.6 times) away from SportyBet's chance is treated as a misread and ignored. "Strong" needs evidence.
   A long shot is never lifted above its own chance. Every result carries `basis` and a `trace` (posted, de-vigged,
   model, trust, final) so any number can be followed back.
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
