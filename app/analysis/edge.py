"""The money numbers of one pick, in plain terms: edge, margin and a suggested stake.
Edge is our estimate against the price. It is only as good as the estimate, so a pick judged on prices alone shows
no edge, and no stake is suggested for it."""
from . import devig


UNPROVEN_CAP = 0.01      # most of the bankroll on one pick until finished games show the estimate holds up
PROOF_NEEDED = 100       # finished strong picks needed for that


def proven(con):
    """(have the strong picks won at least as often as SportyBet's own chances said, over enough of them?, how many)."""
    from . import record
    g = record.summary(con)[0]["strong"]
    n = g["won"] + g["lost"]
    return n >= PROOF_NEEDED and g["won"] > g["expected"], n


def numbers(c, bankroll=None, fraction=0.25, cap=0.05):
    odds, book, est = c.get("odds"), c.get("prob"), c.get("adjusted")
    if not odds or odds <= 1 or not book or est is None:
        return None
    push = c.get("push") or 0.0
    ev = est * odds + push - 1.0                 # profit per 1 staked, on our estimate
    margin = 1.0 - (book * odds + push)          # what the bookmaker keeps per 1 staked, on its own chance; stakes given back are not kept
    share = devig.kelly_fraction(est, odds, push_prob=push, fraction=fraction, max_kelly=cap) if c.get("basis") != "prices only" else 0.0
    if c.get("kelly") is not None:                # the full check: no stake unless the edge is bigger than our possible error
        share = min(share, c["kelly"] * fraction / 0.25)
    small = ev > 0 and share <= 0 and c.get("basis") != "prices only"
    out = {"ev": ev, "margin": margin, "break_even": (1.0 - push) / odds, "push": push, "share": share, "cash": None,
           "note": None if share > 0 else ("Judged on prices alone, so no edge can be claimed." if c.get("basis") == "prices only"
                                           else "The edge is smaller than our own possible error, so no stake." if small
                                           else "No edge on our estimate, so no stake.")}
    if bankroll and share > 0:
        out["cash"] = round(float(bankroll) * share, 2)
    return out
