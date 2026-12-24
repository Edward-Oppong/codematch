"""The money numbers of one pick, in plain terms: edge, margin and a suggested stake.
Edge is our estimate against the price. It is only as good as the estimate, so a pick judged on prices alone shows
no edge, and no stake is suggested for it."""
from . import devig


def numbers(c, bankroll=None, fraction=0.25):
    odds, book, est = c.get("odds"), c.get("prob"), c.get("adjusted")
    if not odds or odds <= 1 or not book or est is None:
        return None
    push = c.get("push") or 0.0
    ev = est * odds + push - 1.0                 # profit per 1 staked, on our estimate
    margin = 1.0 - book * odds                   # what the bookmaker keeps per 1 staked, on its own chance
    share = devig.kelly_fraction(est, odds, push_prob=push, fraction=fraction, max_kelly=0.05) if c.get("basis") != "prices only" else 0.0
    out = {"ev": ev, "margin": margin, "share": share, "cash": None,
           "note": None if share > 0 else ("Judged on prices alone, so no edge can be claimed." if c.get("basis") == "prices only"
                                           else "No edge on our estimate, so no stake.")}
    if bankroll and share > 0:
        out["cash"] = round(float(bankroll) * share, 2)
    return out
