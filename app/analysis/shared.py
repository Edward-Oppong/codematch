"""A set of booking codes side by side: the games they share, three ready answers for each of those games, and what to change in each code.

compare(): a game in several codes, with the safest pick any code made, the common ground (the best paid bet that wins whenever theirs do) and
           the most picked one. How many codes hold a pick says what people like, not what wins, so it never changes a chance.
repair():  one code, pick by pick: kept, swapped inside the same game, or taken out. The rule is the price: a pick that costs more than KEEP per 100
           gives way to a bet of its game that is likelier and cheaper, or goes.
"""
import math
import time

from .. import store
from . import bet_types, consensus, markets, outside, ranking, target, words

KEEP = 5.0                 # a pick that costs at most this much per 100 stays (Eddie's rule for repairing codes, 27 Dec 2026)
MIN_ODDS = 1.10
STRONG_PICK = 0.80         # a pick that wins less often than this is weak: one loss ends the whole code (Eddie, 31 Dec 2026)
WORTH = 0.10               # a code is cut down until it wins at least 1 time in 10
VERDICTS = "slips_verdicts"
SURE = bet_types.SURE


def _key(s):
    return (s["eventId"], str(s["marketId"]), s.get("specifier") or "", str(s["outcomeId"]))


def _sel(leg):
    return {"eventId": leg["event_id"], "marketId": leg.get("market_id"), "specifier": leg.get("specifier") or "", "outcomeId": leg.get("outcome_id")}


def _say(label, match, sel, now, bb):
    home, _, away = (match or "").partition(" v ")
    return words.say(label, home, away, {"mid": sel["marketId"], "spec": sel.get("specifier") or "", "odesc": (now or {}).get("odesc")}, bb)


def _priced(now):
    """(odds, chance, cost per 100) of a saved bet as it stands now. Where the stake can come back, that part costs nothing."""
    ret = now["ret"] if now.get("ret") is not None else now["odds"] * now["prob"]
    return now["odds"], now["prob"], 100 * (1 - ret)


def compare(con, legs_by_code, now_ms, min_codes=2):
    """[{event_id, match, league, start_ms, codes, n_codes, disagree, options: [{say, tags, n, codes, odds, prob, cost, sel}]}], the most shared first.
    Only games still to be played. tags: safest, common, popular."""
    open_legs = {c: [l for l in legs if (l.get("start_ms") or 0) > now_ms] for c, legs in legs_by_code.items()}
    cache = {}

    def get_event(eid):
        if eid not in cache:
            cache[eid] = (store.get_event(con, eid) or (None,))[0]
        return cache[eid]
    out = []
    for f in consensus.fixtures(open_legs, get_event, min_codes):
        ev = cache.get(f["event_id"])
        bb = bool(ev) and (ev.get("sport") or {}).get("id") == "sr:sport:2" or any(l.get("sport_id") == "sr:sport:2" for c in f["codes"] for l in open_legs[c] if l["event_id"] == f["event_id"])
        rows = {}

        def add(p, tag, codes, odds, label):
            if not p or not p.get("sel"):
                return
            k = _key(p["sel"])
            if k not in rows:
                now = store.find_picks(con, [p["sel"]])[0]
                if ev and not now:                       # the game is in, and this bet is not on offer any more
                    return
                o, pr, cost = _priced(now) if now else (odds, p.get("prob"), 100 * (1 - odds * p["prob"]) if p.get("prob") else None)
                if not pr:
                    return
                push = p.get("refund") or bool((now or {}).get("push_prob"))
                rows[k] = {"sel": p["sel"], "label": label, "say": _say((now or {}).get("label") or label, f["match"], p["sel"], now, bb), "odds": o, "prob": pr, "cost": cost,
                           "push": push, "tags": [], "codes": codes, "n": len(codes), "live": bool(now), "event_id": f["event_id"], "match": f["match"]}
            if tag:
                rows[k]["tags"].append(tag)
        for p in f["picks"]:
            add(p, None, p["codes"], (p["odds_min"] + p["odds_max"]) / 2, p["label"])
        chosen = list(rows.values())
        if not chosen:
            continue
        max(chosen, key=lambda r: (r["prob"], r["odds"]))["tags"].append("safest")
        top = max(chosen, key=lambda r: (r["n"], r["prob"]))
        if top["n"] >= 2:                                # every code picked something else: nothing is the most picked
            top["tags"].append("popular")
        if f["common"] and f["common"]["odds"] >= MIN_ODDS:      # 1.04 on common ground is no help to anyone
            add(f["common"], "common", [], f["common"]["odds"], f["common"]["label"])
        order = {"safest": 0, "common": 1, "popular": 2}
        opts = sorted(rows.values(), key=lambda r: (min((order[t] for t in r["tags"]), default=9), -r["n"], -r["prob"]))
        win = sorted({r["say"] for r in chosen if r["say"].endswith(" to win")})
        out.append({k: f[k] for k in ("event_id", "match", "league", "start_ms", "codes", "n_codes")} | {"disagree": f["conflicts"][:1] or ([tuple(win[:2])] if len(win) > 1 else []), "options": opts, "imported": f["imported"]})
    return out


def for_odds(games, goal):
    """The likeliest set of picks from these games that reaches the total odds, one a game, as a set of bet keys, with its totals. (None, None) when out of reach."""
    got = target.best_for_odds([[{**o, "ret": o["odds"] * o["prob"]} for o in g["options"] if not o["push"]] for g in games], goal)
    return ({_key(o["sel"]) for o in got}, target.totals(got)) if got else (None, None)


def options_of(con, event_ids, now_ms):
    """{event id: [bet]} of the fetched games among these: every bet that can be priced, the outside price taken in."""
    want, out = set(event_ids), {}
    if not want:
        return out
    last = con.execute(f"SELECT MAX(start_ms) AS m FROM events WHERE event_id IN ({','.join('?' * len(want))})", list(want)).fetchone()["m"]
    for sport in ("fb", "bb"):
        for g, cands in ranking.games(con, sport, now_ms, (last or now_ms) + 1, types={"lo": MIN_ODDS, "hi": 1000, "minp": 2}):
            if g["event_id"] in want:
                out[g["event_id"]] = cands
    return out


def _side(label, match):
    """home or away: the team a bet is for, from its name, or None when it is for neither."""
    name, _, pick = (label or "").rpartition(": ")
    home, _, away = (match or "").partition(" v ")
    for text in (pick, name if pick.strip().lower() == "yes" else ""):
        text = text.strip().lower()
        for side, team in (("home", home), ("away", away)):
            if text.startswith(side) or team and text.startswith(team.lower()):
                return side
    return None


def _fits(c, info, label, match):
    """How a bet sits beside the pick it would replace: 0 when it wins whenever that one does, 1 when they are about other things, None when they
    are for different teams or cannot both win."""
    got = markets.leg_info(c.get("mid"), c.get("spec") or "", c.get("odesc") or "", tuple((match or " v ").split(" v ", 1)))
    how = markets.relation(got, info) if got and info else None
    if how == "conflict":
        return None
    if how != "a_covers_b":
        a, b = _side(c["label"], match), _side(label, match)
        if a and b and a != b:
            return None
    return 0 if how == "a_covers_b" else 1


def verdicts(con):
    """{id of a weak pick: what the AI said about it} of the last hours."""
    got = store.get_blob(con, VERDICTS)
    now = time.time()
    return {k: v for k, v in (got[0] if got else {}).items() if now - v.get("at", 0) < 6 * 3600}


def keep_verdicts(con, new):
    store.put_blob(con, VERDICTS, "meta", {**verdicts(con), **{k: {**v, "at": int(time.time())} for k, v in new.items()}})
    con.commit()


def _apart(r, label, c):
    """Two different bets can read the same in plain words (to win, and to win with an early payout): then SportyBet's own names stand beside them."""
    if r["new"] and r["new"]["say"] == r["say"]:
        r["say"] += f" ({label.split(': ', 1)[0]})"
        r["new"]["say"] += f" ({c['label'].split(': ', 1)[0]})"


def report(d, legs, now_ms):
    """A code as it was given to him, for the page that shows it: d is its repair(), for the words and the prices. {n, odds, prob, back, left, started, notes}."""
    live = [r for r in d["rows"] if (r["start_ms"] or 0) > now_ms]
    for r in d["rows"]:
        r["over"] = r not in live
        if r["over"]:                                     # SportyBet sends the chance of this minute for a game that is on, beside the odds of before it
            r["prob"] = r["cost"] = None
        r["marks"] = (["weak"] if r["prob"] and r["prob"] < STRONG_PICK else []) + (["dear"] if r["cost"] is not None and r["cost"] > KEEP else [])
    known = bool(live) and all(r["prob"] for r in live)
    odds, then = math.prod(r["odds"] for r in d["rows"]), math.prod(l["odds"] for l in legs)
    return {"n": len(legs), "odds": odds, "then": then if abs(odds / then - 1) > 0.02 else None, "prob": math.prod(r["prob"] for r in live) if known else None,
            "back": 100 * math.prod(r["odds"] * r["prob"] for r in live) if known and len(live) == len(d["rows"]) else None,
            "left": len(live), "weak": sum("weak" in r["marks"] for r in d["rows"]), "dear": sum("dear" in r["marks"] for r in d["rows"]),
            "worst": min((r for r in live if r["prob"]), key=lambda r: r["prob"], default=None) if len(live) > 1 else None}


def to_odds(con, legs, by_game, now_ms, goal, refused=()):
    """The code rebuilt to total odds of about goal from its own games: the likeliest set of picks that reaches it, one a game, his own pick where it is part of the best
    way, never a bet against it. refused: bets the AI did not want. Returns (repair() shaped result, [chosen bet]) or (None, the most these games can reach)."""
    from .codes import leg_info
    base = repair(con, legs, by_game, now_ms, "odds")
    pool, no = {}, set(refused)
    for l in legs:
        if (l.get("start_ms") or 0) <= now_ms or l["event_id"] not in by_game or [x["event_id"] for x in legs].count(l["event_id"]) > 1:
            continue
        info, label, k = leg_info(l), f'{l["market"]}: {l["pick"]}', _key(_sel(l))
        pool[l["event_id"]] = [c for c in by_game[l["event_id"]] if _key(c["sel"]) not in no and not c["push"] and c["cost"] <= bet_types.CEILING and c["prob"] >= 0.35
                               and (_key(c["sel"]) == k or c["type"] not in bet_types.UNSEEN and _fits(c, info, label, l["match"]) is not None)]
    games = [g for g in pool.values() if g]
    got = (target.best_with_min_legs(games, goal, min(2, len(games))) or target.best_for_odds(games, goal)) if games else None
    if not got:
        return None, math.prod(max(c["odds"] for c in g) for g in games) if games else None
    chosen = {c["event_id"]: c for c in got}
    for r in base["rows"]:
        c = chosen.get(r["event_id"])
        r.update(ai=None, ask=None, new=None)
        if c is None:
            if r["why"] != "the game has started":
                r.update(act="out", why="its game is not fetched" if r["event_id"] not in by_game else "these odds are reached more safely without it")
        elif _key(c["sel"]) == _key(r["sel"]):
            r.update(act="keep", why=None, odds=c["odds"], prob=c["prob"], cost=c["cost"])
        else:
            r.update(act="swap", why="this bet fits the odds you want with a better chance",
                     new={"say": words.say(c["label"], c["home"], c["away"], c, bool(c.get("sport_id") == "sr:sport:2")), "odds": c["odds"], "prob": c["prob"], "cost": c["cost"], "sel": c["sel"]})
            _apart(r, next(f'{l["market"]}' for l in legs if l["event_id"] == r["event_id"]), c)
    use = [r["new"] or r for r in base["rows"] if r["act"] in ("keep", "swap")]
    base.update(after={"n": len(use), "odds": math.prod(x["odds"] for x in use), "prob": math.prod(x["prob"] for x in use)}, sels=[x["sel"] for x in use],
                changed=sum(r["act"] != "keep" for r in base["rows"]), unknown=0, blind=0)
    return base, got


def unseen(d):
    """Picks that would go into this fixed code and that the AI has not decided yet. A pick of a game that is not fetched cannot be decided."""
    return [r for r in d["rows"] if r["act"] in ("keep", "swap", "unknown") and not r["ai"]]


def repair(con, legs, by_game, now_ms, aim="chance", said=None, memo=None):
    """{rows: [{match, start_ms, say, odds, prob, cost, act: keep | swap | out | cut | unknown, why, new, ask, ai}], before, after, sels}. before and after: total
    odds and chance of the picks still to be played. aim: chance looks at every pick that costs too much or wins less than 8 times in 10, swaps it for a strong bet
    of the same game or takes it out, then takes the weakest picks out until the code wins 1 time in 10; odds only swaps dear picks for the bet that pays most
    and still wins as often. said: what the AI decided about weak picks (verdicts), which goes before the rule. ask: what to put to the AI about this pick."""
    from . import supervisor
    from .codes import leg_info
    rows, games, said, memo = [], [l["event_id"] for l in legs], said or {}, memo if memo is not None else {}
    for l in legs:
        sel, bb, label = _sel(l), l.get("sport_id") == "sr:sport:2", f'{l["market"]}: {l["pick"]}'
        k = _key(sel)
        if k not in memo:
            memo[k] = store.find_picks(con, [sel])[0]
        now = memo[k]
        odds, prob, cost = _priced(now) if now else (l["odds"], l.get("prob"), None)
        cands = by_game.get(l["event_id"])
        same = next((c for c in cands or [] if _key(c["sel"]) == k), None)
        if same:
            odds, prob, cost = same["odds"], same["prob"], same["cost"]
        r = {"match": l["match"], "league": l.get("league"), "start_ms": l.get("start_ms"), "say": _say((now or {}).get("label") or label, l["match"], sel, now, bb), "odds": odds, "prob": prob, "cost": cost,
             "sel": sel, "event_id": l["event_id"], "new": None, "act": "keep", "why": None, "ask": None, "ai": None}
        rows.append(r)
        if (l.get("start_ms") or 0) <= now_ms:
            r.update(act="out", why="the game has started")
            continue
        weak = aim == "chance" and prob is not None and prob < STRONG_PICK
        if cands is None:
            r.update(act="out", why=f"it wins only {prob:.0%} of the time, and its game is not fetched, so nothing better is known") if weak else \
                r.update(act="unknown", why="this game is not fetched, so the price could not be checked")
            continue
        dear = not now or cost is None or cost > KEEP
        if not dear and not weak:                                            # strong: it stays, if the AI agrees
            r["ask"] = {"id": f'{l["event_id"]}#{sel["marketId"]}|{sel["specifier"]}|{sel["outcomeId"]}|', "options": [same]} if same else None
            v = said.get(r["ask"]["id"]) if same else None
            if v:
                r.update(act="out" if v["choice"] is None else "keep", ai=v["reason"] or "No reason given.")
            elif same and supervisor._approved(con, sel, {"odds": odds}):
                r["ai"] = "It approved this pick on another page."
            continue
        info = leg_info(l)
        type_ = same["type"] if same else bet_types.of_market(con, l["event_id"], sel["marketId"])
        floor = max(prob or 0, STRONG_PICK if aim == "chance" else 0)
        better = [c for c in cands if c["cost"] <= KEEP and c["odds"] >= MIN_ODDS and c["prob"] >= floor and c["type"] not in bet_types.UNSEEN and _key(c["sel"]) != k]
        better = [(c, fit) for c, fit in ((c, _fits(c, info, label, l["match"])) for c in better) if fit is not None]
        why = "it is no longer on offer" if not now else f"it costs {cost:.0f} per 100" if dear and cost is not None else f"it wins only {prob:.0%} of the time" if weak else "its price is not known"
        c = None
        if better and games.count(l["event_id"]) == 1:
            if aim == "odds":
                alike = [x for x in better if (x[1] == 0 or x[0]["type"] == type_) and x[0]["odds"] >= 0.6 * odds]      # the same idea first, when it pays near enough
                c = max(alike or better, key=lambda x: (round(x[0]["odds"], 1), -x[0]["cost"]))[0]
            else:
                c = min(better, key=lambda x: (x[1], outside.rank(x[0]), x[0]["type"] != type_, x[0]["cost"], -x[0]["prob"]))[0]
        new = c and {"say": words.say(c["label"], c["home"], c["away"], c, bb), "odds": c["odds"], "prob": c["prob"], "cost": c["cost"], "sel": c["sel"]}
        if new:
            r.update(act="swap", why=why, new=new)
            _apart(r, label, c)
        else:
            r.update(act="out", why=why + ("" if better else ", and its game has nothing better"))
        if now and same and (new or not dear):            # a dear pick with nothing better is out by the price rule: nothing to ask
            r["ask"] = {"id": f'{l["event_id"]}#{sel["marketId"]}|{sel["specifier"]}|{sel["outcomeId"]}|{c["label"] if c else ""}', "options": [same] + ([c] if c else [])}
            v = said.get(r["ask"]["id"])
            if v:
                act = "out" if v["choice"] is None else "swap" if v["choice"] == 1 and new else "keep"
                r.update(act=act, new=new if act == "swap" else None, ai=v["reason"] or "No reason given.", why=None)
    live = [r for r in rows if r["why"] != "the game has started"]
    use = [r for r in rows if r["act"] not in ("out", "cut")]
    if aim == "chance":
        chance = lambda xs: math.prod((r["new"] or r)["prob"] for r in xs) if all((r["new"] or r).get("prob") for r in xs) else None
        while len(use) > 1 and (chance(use) or 1) < WORTH:
            last = min(use, key=lambda r: (r["new"] or r)["prob"])
            last.update(act="cut", why="the code is too long to win, and this is one of its weakest picks")
            use.remove(last)
    kept = [r["new"] or r for r in use]
    total = lambda xs: {"n": len(xs), "odds": math.prod(x["odds"] for x in xs), "prob": math.prod(x["prob"] for x in xs) if all(x.get("prob") for x in xs) else None} if xs else None
    return {"rows": rows, "before": total(live), "after": total(kept), "sels": [x["sel"] for x in kept if x["sel"]["marketId"] and x["sel"]["outcomeId"]], "started": len(rows) - len(live),
            "changed": sum(r["act"] in ("swap", "out", "cut") for r in rows), "unknown": sum(r["act"] == "unknown" for r in rows),
            "blind": sum(r["act"] in ("keep", "swap") and not r["ask"] and not r["ai"] for r in rows)}          # picks the AI cannot be asked about
