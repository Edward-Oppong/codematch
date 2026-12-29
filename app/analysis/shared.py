"""A set of booking codes side by side: the games they share, three ready answers for each of those games, and what to change in each code.

compare(): a game in several codes, with the safest pick any code made, the common ground (the best paid bet that wins whenever theirs do) and
           the most picked one. How many codes hold a pick says what people like, not what wins, so it never changes a chance.
repair():  one code, pick by pick: kept, swapped inside the same game, or taken out. The rule is the price: a pick that costs more than KEEP per 100
           gives way to a bet of its game that is likelier and cheaper, or goes.
"""
import math

from .. import store
from . import bet_types, consensus, markets, outside, ranking, target, words

KEEP = 5.0                 # a pick that costs at most this much per 100 stays (Eddie's rule for repairing codes, 27 Dec 2026)
MIN_ODDS = 1.10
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


def repair(con, legs, by_game, now_ms, aim="chance"):
    """{rows: [{match, start_ms, say, odds, prob, cost, act: keep | swap | out | unknown, why, new}], before, after, sels}. before and after: total odds and
    chance of the picks still to be played. aim: chance swaps for the best paid bet that wins at least 6 times in 10; odds for the one that pays most and still
    wins as often as the pick did, so the total odds stay close."""
    from .codes import leg_info
    rows, games = [], [l["event_id"] for l in legs]
    for l, now in zip(legs, store.find_picks(con, [_sel(l) for l in legs])):
        sel, bb, label = _sel(l), l.get("sport_id") == "sr:sport:2", f'{l["market"]}: {l["pick"]}'
        odds, prob, cost = _priced(now) if now else (l["odds"], l.get("prob"), None)
        cands = by_game.get(l["event_id"])
        same = next((c for c in cands or [] if _key(c["sel"]) == _key(sel)), None)
        if same:
            odds, prob, cost = same["odds"], same["prob"], same["cost"]
        r = {"match": l["match"], "start_ms": l.get("start_ms"), "say": _say((now or {}).get("label") or label, l["match"], sel, now, bb), "odds": odds, "prob": prob, "cost": cost,
             "sel": sel, "event_id": l["event_id"], "new": None, "act": "keep", "why": None}
        rows.append(r)
        if (l.get("start_ms") or 0) <= now_ms:
            r.update(act="out", why="the game has started")
            continue
        if cands is None:
            r.update(act="unknown", why="this game is not fetched, so the pick could not be checked")
            continue
        if now and cost is not None and cost <= KEEP:
            continue
        info = leg_info(l)
        type_ = same["type"] if same else bet_types.of_market(con, l["event_id"], sel["marketId"])
        floor = max(prob or 0, SURE if aim == "chance" else 0)
        better = [c for c in cands if c["cost"] <= KEEP and c["odds"] >= MIN_ODDS and c["prob"] >= floor and _key(c["sel"]) != _key(sel)]
        better = [(c, fit) for c, fit in ((c, _fits(c, info, label, l["match"])) for c in better) if fit is not None]
        why = "it is no longer on offer" if not now else f"it costs {cost:.0f} per 100"
        if not better or games.count(l["event_id"]) > 1:
            r.update(act="out", why=why + ("" if better else ", and its game has nothing better"))
            continue
        if aim == "odds":
            alike = [x for x in better if (x[1] == 0 or x[0]["type"] == type_) and x[0]["odds"] >= 0.6 * odds]      # the same idea first, when it pays near enough
            c = max(alike or better, key=lambda x: (round(x[0]["odds"], 1), -x[0]["cost"]))[0]
        else:
            c = min(better, key=lambda x: (x[1], outside.rank(x[0]), x[0]["type"] != type_, x[0]["cost"], -x[0]["prob"]))[0]
        r.update(act="swap", why=why, new={"say": words.say(c["label"], c["home"], c["away"], c, bb), "odds": c["odds"], "prob": c["prob"], "cost": c["cost"], "sel": c["sel"]})
    use = [r["new"] or r for r in rows if r["act"] != "out"]
    live = [r for r in rows if r["why"] != "the game has started"]
    total = lambda xs: {"n": len(xs), "odds": math.prod(x["odds"] for x in xs), "prob": math.prod(x["prob"] for x in xs) if all(x.get("prob") for x in xs) else None} if xs else None
    return {"rows": rows, "before": total(live), "after": total(use), "sels": [x["sel"] for x in use if x["sel"]["marketId"] and x["sel"]["outcomeId"]], "started": len(rows) - len(live),
            "changed": sum(r["act"] in ("swap", "out") for r in rows), "unknown": sum(r["act"] == "unknown" for r in rows)}
