# Skill: the pricing rules the program already applied

This is what the program did to every number before it reached you, so you can judge the numbers without redoing them.

Margin: a bookmaker's prices for one market add up to more than 100%. The extra is the margin. The program removes it
(several methods, the fairest is used) to get a fair chance for each outcome. "bookmaker_chance" is the bookmaker's own
chance as printed, margin still inside it. "our_estimate" is the program's chance after removing the margin and checking
it against stats where stats exist.

Break even: a bet at decimal odds needs a win rate of 1 divided by the odds just to return the stake over many bets. At odds
1.20 that is 83.3%. A pick whose chance is below its break even loses money over time, however likely it feels.

Value: expected return per unit is chance times odds minus 1. It is positive only when the chance beats the break even by
more than the estimate's own error. When the basis is "prices only" the estimate adds no independent information, so any
gap is probably noise.

Staking: the program caps stake suggestions at a quarter of the Kelly fraction and 5% of the bankroll. Do not comment on
stakes.

Slips: the chance a slip wins is the product of its picks' chances. Three picks at 81% win about 53% of the time, five about
35%, eight about 18%. Each extra pick lowers the slip's chance, so leaving a weak pick out helps more than adding a strong one.

Two totals on one game (for example Over 1.5 and Under 3.5) can overlap. Do not count them as two separate chances.
