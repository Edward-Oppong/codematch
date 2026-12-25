"""The last check before a pick is shown or put in a slip. Every layer above can be wrong in its own way, so this one
looks only at the finished pick and holds back anything that should not go out, with the reason (shown on the page).

Held back:
  invalid   odds of 1.0 or less, or a chance outside 0 to 1
  started   the game has started or starts within ten minutes (a code needs time to be fetched and made)
  invalid   also odds x chance above 1.10, which no real price gives
  stale     SportyBet's odds for the game were saved more than MAX_ODDS_AGE_H hours ago, so they may have moved
  verdict   the reasoning layer rates the pick AVOID or CAUTION
  unreadable  (football) the pick can't be read into the scores it wins on, so it can't be weighed against others
"""
import time

MAX_ODDS_AGE_H = 12
START_MARGIN_MS = 600_000      # a pick is held when the game starts within 10 minutes: fetching and making a code takes time
MAX_RETURN = 1.10              # odds x chance (plus refund chance) above this means the price and chance do not belong together
REASONS = {"invalid": "odds or chance looked wrong", "started": "already started", "stale": "odds too old, refresh them",
           "verdict": "rated too risky", "unreadable": "its meaning could not be read"}


def check(pick, now_ms, saved_at=None, verdict=None, readable=True):
    """None when the pick may go out, else one of REASONS' keys."""
    odds, prob = pick.get("odds"), pick.get("prob")
    if odds is None or prob is None or not (odds > 1.0) or not (0.0 < prob < 1.0 + 1e-9):
        return "invalid"
    if odds * prob + (pick.get("push") or 0) > MAX_RETURN:
        return "invalid"            # real prices return 0.80 to 0.99 of a stake; above 1.10 something was read wrongly
    if pick.get("start_ms") is not None and pick["start_ms"] <= now_ms + START_MARGIN_MS:
        return "started"
    if saved_at and now_ms / 1000 - saved_at > MAX_ODDS_AGE_H * 3600:
        return "stale"
    if verdict in ("AVOID", "CAUTION"):
        return "verdict"
    if not readable:
        return "unreadable"
    return None


def held_text(held):
    """{'stale': 3, 'verdict': 40} -> '3 odds too old, refresh them; ...' for the page (verdict holds aren't listed:
    they are the normal case)."""
    parts = [f"{n} {REASONS[k]}" for k, n in held.items() if n and k != "verdict"]
    return "; ".join(parts)


def filter_ticked(con, sels, now=None):
    """Of the picks a person ticked, drop those on games that have started (SportyBet refuses them) and say why.
    Old odds are not dropped here: they are re-fetched before the code is made. Returns (kept, notes)."""
    now = now or now_ms()
    kept, notes = [], []
    for s in sels:
        r = con.execute("SELECT home, away, start_ms FROM events WHERE event_id=?", (s["eventId"],)).fetchone()
        if r and r["start_ms"] is not None and r["start_ms"] <= now + 120_000:
            notes.append({"why": f"{r['home']} v {r['away']} has already started, so that pick was left out."})
        else:
            kept.append(s)
    return kept, notes


def now_ms():
    return int(time.time() * 1000)
