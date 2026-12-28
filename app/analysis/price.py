"""Cost: what a bet loses on average for every 100 staked.
    cost = 100 x (1 - what comes back per 1 staked)
It decides which games are worth asking stats for. Which bets are shown, and in what order, is ranking.py."""
SYSTEM_LIMIT = 3.0        # up to this, every stat is asked for
MARKET_LIMIT = 5.0        # up to this, the main stats; above it, none
MIN_ODDS = 1.20           # below this a win pays almost nothing
KEEP_DAYS = 14


def cost(p):
    """What this option loses on average per 100 staked, or None when that is not known."""
    return 100 * (1 - p["ret"]) if p.get("ret") else None


def save_fair(con, mid, best):
    """This game passed the price check: its cheapest option, kept as fair:<match>."""
    import time
    from .. import store
    con.execute("DELETE FROM blobs WHERE key LIKE 'fair:%' AND saved_at<?", (int(time.time()) - KEEP_DAYS * 86400,))
    store.put_blob(con, f"fair:{mid}", "meta", {**best, "ts": int(time.time())})


def fair_games(con):
    """{match number: its cheapest option} of every game that passed the price check."""
    import json
    return {r["key"].split(":")[-1]: json.loads(r["body"]) for r in con.execute("SELECT key, body FROM blobs WHERE key LIKE 'fair:%'")}


def cheapest(ev):
    """The option that costs least among those a pick could be, as {label, odds, prob, cost, mid, spec, odesc}, or None."""
    from ..store import _priced_by_family
    from .choice import FAMILIES
    sport = "bb" if ((ev.get("sport") or {}).get("id") or "") == "sr:sport:2" else "fb"
    best = None
    for family, options in _priced_by_family(ev).items():
        if family not in FAMILIES[sport]:
            continue
        for label, p in options.items():
            if p.get("cond") or not p.get("ret") or p["odds"] < MIN_ODDS:
                continue
            c = cost(p)
            if best is None or c < best["cost"]:
                best = {"label": label, "odds": p["odds"], "prob": p["prob"], "cost": c, "mid": p.get("mid"),
                        "spec": p.get("spec") or "", "odesc": p.get("odesc") or ""}
    return best


def worth_a_look(ev):
    """(is anything in this game fairly priced, its cheapest option)"""
    best = cheapest(ev)
    return best is not None and best["cost"] <= MARKET_LIMIT, best
