"""The first price check: is anything in this game cheap enough to look at further?

Cost is what the bet loses on average for every 100 staked:
    cost = 100 x (1 - what comes back per 1 staked)
A game where every option costs more than MARKET_LIMIT can never give a pick, so its stats are not worth asking for."""
SYSTEM_LIMIT = 3.0        # the system chooses the market
MARKET_LIMIT = 5.0        # the person chooses the market
MIN_ODDS = 1.10           # below this a win pays almost nothing


def cheapest(ev):
    """The lowest cost per 100 among the options the app can price, or None when it can price none."""
    from ..store import _priced_by_family
    best = None
    for options in _priced_by_family(ev).values():
        for p in options.values():
            if p.get("cond") or not p.get("ret") or p["odds"] < MIN_ODDS:
                continue
            cost = 100 * (1 - p["ret"])
            best = cost if best is None or cost < best else best
    return best


def worth_a_look(ev):
    cost = cheapest(ev)
    return cost is not None and cost <= MARKET_LIMIT, cost
