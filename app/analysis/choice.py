"""The filters on the Picks page, and the options each game offers inside them.

The filters are the law: the program's first pick, and anything the supervisors may swap it for, always fit them.
"""
import re
import zlib

from . import target, today

FAMILIES = {"fb": ["goals", "corners", "bookings"], "bb": ["lines", "totals", "halves", "quarters"]}
SETTLED = ("goals", "lines", "totals")      # what a final score can settle, so what the track record keeps
MARKETS = {"fb": [("", "All markets"), ("winner", "Winner and double chance"), ("goals", "Goals over and under"), ("btts", "Both teams to score"),
                  ("handicap", "Handicap"), ("halves", "Halves"), ("corners", "Corners"), ("bookings", "Bookings")],
           "bb": [("", "All markets"), ("winner", "Winner"), ("handicap", "Handicap"), ("totals", "Total points"),
                  ("team_totals", "Team points"), ("halves", "Halves"), ("quarters", "Quarters")]}
ZONES = {"low": (1.10, 1.50), "medium": (1.50, 2.00), "high": (2.00, 10.0)}
DIRS = [("all", "Overs and unders"), ("no_unders", "No unders"), ("over", "Overs only"), ("under", "Unders only")]
DEFAULTS = {"fam": "", "zone": "", "lo": 1.20, "hi": 10.0, "minp": 30.0, "dir": "all", "tid": [], "goal": None, "days": "3", "mids": [], "show": 0, "at": None, "own": False}
AUTO = {"lo": 1.05, "hi": 1000.0, "minp": 80.0, "blend": True}              # nothing chosen: the same rules for every game; 8 wins in 10 since 2 Jan 2027 (Eddie), 6 before
HIGH, LOW_ODDS, WORSE = 0.90, 1.10, 2.0      # the blend: bets that win 9 times in 10 from 1.05, those that win 8 in 10 from 1.10
WIDER = 60.0                # only for a slip that cannot reach its total odds with such picks
MARKET_DEFAULTS = {"lo": 1.10, "hi": 50.0, "minp": 10.0}     # kinds of market he ticked himself: a player to score is a fair wish at 30%, so the net is wider
MAX_GAMES = 80              # games given to the supervisors, all of them reviewed
WINS = (10.0, 30.0, 50.0, 60.0, 70.0, 80.0, 90.0, 95.0)   # "wins at least so many times in 10" on the page, in percent
CLOSE = 0.03                # options this near the best price are worth the supervisors' look
_HALF = re.compile(r"\b(1H|2H|1st half|2nd half|halves|half|HT)\b", re.I)
_WINNER = ("1X2", "Double Chance", "Draw No Bet", "Home No Bet", "Away No Bet", "Winner")


def win_words(w):
    """90 -> '9 times in 10'. Nothing wins every time, so 10 in 10 says what it means."""
    return "10 times in 10 (95% or more)" if w >= 95 else f"{int(w / 10)} time{'s' if w > 10 else ''} in 10"


def around(at):
    """The odds that count as one number: 2% either way, at least 0.02. A game rarely has a bet at exactly 1.50."""
    gap = max(0.02, at * 0.02)
    return round(max(1.01, at - gap), 2), round(at + gap, 2)


def note(args, f):
    """What to tell the person when the odds and the wins he asked for cannot both be had, or None."""
    want, lo = _number(args.get("minp"), 1, 99, None), _number(args.get("lo"), 1.01, 1000, None)
    if want is None:
        return None
    pays = f"A bet that wins {win_words(want).split(' (')[0]} pays about {100 / want:.2f} at most"
    if f["at"] and f["minp"] < want:
        return f"{pays}, so none is at {f['at']:g}. These win at least {win_words(f['minp'])}."
    if not f["at"] and lo and f["lo"] < min(lo, _number(args.get("hi"), 1.01, 1000, lo)):
        return f"{pays}, so the odds start from {f['lo']:g} here."
    if f["minp"] < want:
        return f"{pays}, so none is at these odds. These win at least {win_words(f['minp'])}."
    return None


def said(args, f):
    """His own choice in words: 'odds 3 to 5, wins at least 8 times in 10'. None when he chose nothing."""
    if not f.get("own"):
        return None
    out, lo, hi = [], _number(args.get("lo"), 1.01, 1000, None), _number(args.get("hi"), 1.01, 1000, None)
    if f["at"]:
        out.append(f"odds of about {f['at']:g}")
    elif lo or hi:
        out.append(f"odds {f['lo']:g} to {f['hi']:g}" if hi else f"odds of {f['lo']:g} or more")
    if _number(args.get("minp"), 1, 99, None):
        out.append(f"wins at least {win_words(f['minp'])}")
    return ", ".join(out) or None


def _number(v, lo, hi, default):
    try:
        return min(max(float(str(v).replace(",", ".")), lo), hi)
    except (TypeError, ValueError):
        return default


def parse(args, saved=None, sport="fb", base=None):
    """The filters from the address. When it names none: the fixed rules (AUTO). A choice of his own ("own") lives in the address only and is never
    remembered, so an old one cannot quietly narrow the next list. (Older tests, without STRONG, still use the ones of last time.)"""
    base = {**DEFAULTS, **(AUTO if today.STRONG else {}), **(base or {})}
    saved = None if today.STRONG else saved
    if not any(k in args for k in (*DEFAULTS, "f") if k not in ("days", "show")):
        got = {**base, **{k: v for k, v in (saved or {}).items() if k in DEFAULTS}}
    else:
        lo, hi = _number(args.get("lo"), 1.01, 1000, base["lo"]), _number(args.get("hi"), 1.01, 1000, base["hi"])
        at = _number(args.get("at"), 1.01, 1000, None) if args.get("how") == "one" else None
        if at:
            lo, hi = around(at)
        got = {**base, "mids": [m for m in args.getlist("mids") if re.fullmatch(r"\w{1,20}", m)][:400], "fam": args.get("fam") or "", "zone": args.get("zone") or "", "lo": min(lo, hi), "hi": max(lo, hi), "at": at,
               "minp": _number(args.get("minp"), 1, 99, base["minp"]), "dir": args.get("dir") or "all",
               "tid": [t for t in args.getlist("tid") if t][:200], "goal": _number(args.get("goal"), 1.01, 1000, None),
               "own": today.STRONG and any(_number(args.get(k), 1, 1000, None) for k in ("lo", "hi", "minp") + (("at",) if at else ()))}
        got["days"] = (saved or {}).get("days") or DEFAULTS["days"]
    if args.get("days"):
        got["days"] = args["days"]
    got["show"] = int(_number(args.get("show"), 0, 100, 0))
    if got["fam"] not in [k for k, _ in MARKETS[sport]]:
        got["fam"] = ""
    if got["dir"] not in [k for k, _ in DIRS]:
        got["dir"] = "all"
    if got["zone"] not in ZONES:
        got["zone"] = ""
    return simple(got, base) if today.STRONG else got


def simple(f, base):
    """The page asks for an odds range and how often a bet should win, so nothing else filters: a choice saved by an older version must not
    hide games unseen."""
    minp = f["minp"] if f["minp"] in WINS else base["minp"]
    lo, at = f["lo"], f.get("at")
    if (100 / lo <= minp or lo == base["lo"]) and minp >= 90 and not at and lo <= 1.5:      # he asks for bets that nearly always win: the lowest odds give way, not the wins
        lo = 1.02 if minp >= 95 else 1.05           # 1.01 pays next to nothing; he can still type it
    elif 100 / lo <= minp:                          # no bet at these odds wins that often, so the odds asked for lead
        minp = max([w for w in WINS if w < 80 / lo], default=1.0)
    return {**base, "lo": lo, "at": at, "hi": f["hi"], "mids": f["mids"], "days": f["days"], "show": f["show"], "goal": f["goal"], "minp": minp, "own": f.get("own", False), "blend": bool(base.get("blend")) and not f.get("own") and not f["mids"]}


def _odds(f):
    return ZONES[f["zone"]] if f["zone"] else (f["lo"], f["hi"])


def _market(c, fam):
    name = c["label"].split(":", 1)[0]
    if fam in ("corners", "bookings", "quarters"):
        return c.get("family") == fam
    if c.get("family") in ("corners", "bookings", "quarters"):
        return False
    half = c.get("family") == "halves" or bool(_HALF.search(name))
    if fam == "halves":
        return half
    if half:
        return False
    if fam == "winner":
        return " & " not in name and name.startswith(_WINNER)
    if fam == "handicap":
        return "Handicap" in name and "&" not in name
    if fam == "btts":
        return "BTTS" in name and "&" not in name and " or " not in name
    if fam == "team_totals":
        return name.startswith(("Home Total", "Away Total"))
    if fam == "totals":
        return c.get("family") == "totals" and not name.startswith(("Home Total", "Away Total")) and "Odd/Even" not in name
    return bool(re.search(r"\b(Total|Goals|Goal Bounds|Multigoals)\b", name)) and "&" not in name and "Odd" not in name      # goals


def _unseen():
    from .bet_types import UNSEEN
    return UNSEEN


def fits(c, f):
    """True when one option is inside the filters."""
    if f.get("scored") and c.get("type") in _unseen():
        return False
    lo, hi = _odds(f)
    if not (lo - 1e-9 <= c["odds"] < hi if f["zone"] in ("low", "medium") else lo - 1e-9 <= c["odds"] <= hi + 1e-9):
        return False
    if f["goal"] and c.get("push"):
        return False                            # a stake that comes back breaks a total: such a pick can't count towards one
    if c["prob"] * 100 < f["minp"] - 1e-9 or (f["fam"] and not _market(c, f["fam"])):
        return False
    over, under = "Over" in c["label"], "Under" in c["label"]
    return {"all": True, "no_unders": not under, "over": over, "under": under}[f["dir"]]


def blend(event_id, bets, f):
    """A list with both kinds: in about half of the games the bets that win 9 times in 10, in the others those that win 8 to 9 times in 10 and pay more (Eddie, 2 Jan
    2027). The number of the game says which, so a game never changes sides and the AI is not asked again. A game without its kind, or where that costs over WORSE
    per 100 more, gives the other kind."""
    if not f.get("blend") or f["minp"] != AUTO["minp"]:
        return bets
    high = [c for c in bets if c["prob"] >= HIGH]
    low = [c for c in bets if c["prob"] < HIGH and c["odds"] >= LOW_ODDS]
    mine, other = (high, low) if zlib.crc32(str(event_id).encode()) % 2 else (low, high)
    cost = lambda x: min(c.get("cost") or 0 for c in x)
    return other if other and (not mine or cost(mine) > cost(other) + WORSE) else mine


def _chance(c):
    """Our estimate: SportyBet's odds with their margin taken out, moved a little by team stats when there are any."""
    return c["adjusted"] if c.get("adjusted") is not None else c["prob"]


def within(cands, f):
    """The options inside the filters. Expensive ones (4 to 8 lost per 100 staked) count only when nothing cheaper fits."""
    inside = [c for c in cands if fits(c, f)]
    return [c for c in inside if not c.get("costly")] or inside


def options(cands, mode, f, k=4):
    """What one game offers inside the filters, best first. The first is the program's pick; the supervisors keep it, swap
    it for another one here, or leave the game out."""
    inside = within(cands, f)
    if not inside:
        return []
    if mode == "safe":                          # the highest chance; among near equals, the one that costs least
        top = max(_chance(c) for c in inside)
        near = [c for c in inside if _chance(c) >= top - 0.05]
        near.sort(key=lambda c: (round(_chance(c) / 0.02), today._ev(c)), reverse=True)
        return near[:k]
    worth = today.shortlist(inside, "value", k)
    if mode == "value":
        if worth:
            return worth
        pool = [c for c in inside if c.get("basis") != "prices only"] or inside
        pool.sort(key=lambda c: (today._ev(c), c["prob"]), reverse=True)
        return [c for c in pool if today._ev(c) >= today._ev(pool[0]) - CLOSE][:k]
    return today.shortlist(inside, mode, k) or sorted(inside, key=today._PREFER[mode], reverse=True)[:k]


def refused(games, f):
    """(how many prices inside the filters the safety check refused, what the cheapest of them costs per 100 staked)."""
    costs = [-100 * r["ev"] for g, _ in games for r in g.get("refused") or [] if fits(r, f)]
    return len(costs), (min(costs) if costs else None)


def plan(games, mode, f):
    """([(game, options)], games left over): the best priced games first, at most MAX_GAMES. Games still waiting for
    stats have no options and are not in it."""
    if today.STRONG:
        from . import ranking
        return ranking.plan(games, mode if mode in ranking.MODES else "cost", f)
    aim = {}
    if f["goal"]:                               # the likeliest way to the total odds, over every option of every game
        got = target.best_for_odds([within(cands, f) for _, cands in games], f["goal"]) or []
        aim = {c["event_id"]: c for c in got}
    out = []
    for g, cands in games:
        o = options(cands, mode, f)
        want = aim.get(g["event_id"])
        if want:                                # that option goes first; a swap must pay about as much, or the total is missed
            o = [want] + [c for c in within(cands, f) if c is not want and c["odds"] >= want["odds"] * 0.98
                          and _chance(c) >= _chance(want) - 0.03][:3]
        if o:
            out.append((g, o))
    if mode == "safe":
        out.sort(key=lambda x: (x[0]["event_id"] in aim, _chance(x[1][0])), reverse=True)
    else:
        out.sort(key=lambda x: (x[0]["event_id"] in aim, (x[1][0].get("kelly") or 0) > 0, today._ev(x[1][0])), reverse=True)
    return out[:MAX_GAMES], max(0, len(out) - MAX_GAMES)


def saved(settings, sport):
    return (settings.get("picks_filters") or {}).get(sport)
