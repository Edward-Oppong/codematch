"""How the system finds picks: price every bet, rank by cost, one bet a game.

SportyBet's odds already carry form, injuries and results, and SportyBet states its own chance for every outcome of every market. So:
    comes back per 1 staked = odds x chance + chance that the stake is refunded
    cost = 100 x (1 - what comes back)
A backtest on 27,744 football games (28 Dec 2026) found that the cheapest option of a game loses less the lower its cost, and that
Elo, form and shots add nothing to the odds. So nothing here waits for stats, and stats never move a chance or remove a pick.

Nothing is refused for its cost: the page shows the best priced bets there are, cheapest first, each with its cost in plain view.
The first bet of a game is the cheapest inside the filters. The others within CLOSE of it are what the supervisor may choose from.
"""
import re
import time

from .. import store
from . import gate, target

MODES = {"cost": "Lowest cost", "safe": "Highest chance", "pays": "Pays more"}
CLOSE = 1.0             # a supervisor may take another bet that costs at most this much more per 100 staked
K = 5                   # bets a supervisor sees for one game
SAME_CHANCE = 0.015     # two names for one bet carry the same stated chance; more apart than this and they are not taken as the same


def _mid(event_id):
    return str(event_id).split(":")[-1]


def _bet(label, v):
    """The scores a bet wins and is refunded on, or None when that is not known. Two bets with the same scores are the same bet."""
    from . import reasoning
    info = reasoning._mask_obj(label, v)
    return (info["win"], info["push"]) if info and info.get("win") else None


def _number(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def market_name(m):
    """What the person ticks: SportyBet's own name for the kind of market. Two of them are both just called Handicap."""
    if str(m.get("id")) in ("14", "16") and (m.get("name") or "").strip() == "Handicap":
        return "Handicap with a draw option" if str(m["id"]) == "14" else "Asian Handicap"
    return (m.get("name") or m.get("desc") or f"Market {m.get('id')}").strip()


def _raw_label(m, o):
    """A name for a bet the app has no wording for, from SportyBet's own words. A player's market carries his name in desc."""
    spec, name = m.get("specifier") or "", market_name(m)
    filled = bool(m.get("desc") and ("player=" in spec or re.search(r"\b[xX](th)?\b|competitor[12]", name, re.I)))
    if filled:                                          # "Competitor1 to lead by x" is written out in full there: "LA Clippers to lead by 12"
        name = m["desc"].strip()
    out = str(o.get("desc") or "").strip()
    line = re.search(r"(?:total|hcp|goalnr|cornernr|pointnr|quarternr|mapnr|minute|from|to)=([^|]+)", spec)
    if line and not filled and line.group(1) not in out and "variant" not in spec:
        name = f"{name} ({line.group(1)})"
    return f"{name.replace(': ', ' ')}: {out}"


def raw_options(ev, mids=None):
    """Every open bet of these kinds of market (all when None), priced from SportyBet's own odds and chance: {(mid, spec, oid): option}.
    Where a stake can come back, SportyBet states the chance of winning when it does not, so such a bet looks a little dearer here than it is."""
    out = {}
    for m in ev.get("markets") or []:
        mid = str(m.get("id"))
        if mids is not None and mid not in mids:
            continue
        for o in m.get("outcomes") or []:
            odds, prob, void = _number(o.get("odds")), _number(o.get("probability")), _number(o.get("voidProbability")) or 0.0
            if str(o.get("isActive")) == "0" or not odds or odds <= 1 or prob is None or not 0 < prob < 1:
                continue
            spec, oid = m.get("specifier") or "", str(o.get("id"))
            out[(mid, spec, oid)] = {"label": _raw_label(m, o), "odds": odds, "prob": prob, "push_prob": void, "ret": odds * prob + void, "mid": mid,
                                     "spec": spec, "oid": oid, "odesc": str(o.get("desc") or ""), "family": "other", "mkt_at": m.get("_at"), "raw": True}
    return out


def _candidate(g, eid, label, v):
    return {"event_id": eid, "match": f'{g["home"]} v {g["away"]}', "home": g["home"], "away": g["away"], "start_ms": g.get("start_ms"),
            "label": label, "family": v.get("family"), "odds": v["odds"], "prob": v["prob"], "push": v.get("push_prob") or 0, "mid": v.get("mid"),
            "spec": v.get("spec") or "", "odesc": v.get("odesc") or "", "adjusted": v["prob"], "cost": 100 * (1 - v["ret"]), "raw": bool(v.get("raw")),
            "score": v["ret"], "kelly": 0.0, "est_error": 0.0, "verdict": "", "pros": [], "cons": [], "basis": "prices only", "costly": False,
            "sel": {"eventId": eid, "marketId": v.get("mid"), "specifier": v.get("spec") or "", "outcomeId": v.get("oid")}}


def games(con, sport, start_ms, end_ms, families=None, tids=None, mids=None, types=False):
    """[(game row, [every bet that can be priced, cheapest first])] for games that have not started and whose own page, with every
    market, was fetched. mids: only these kinds of market, any kind SportyBet has, player markets too. types: the best bets of every type of
    bet (bet_types.py), each marked with its type; {"lo", "hi", "minp"} instead of True reads only bets near those filters. How far odds moved
    ("move") is filled in later for the few games a page shows (simple.decide)."""
    from . import reasoning, today
    is_bb = sport == "bb"
    sport_id = "sr:sport:2" if is_bb else "sr:sport:1"
    imported = {l["tournament_id"] for l in store.imported_leagues(con, sport_id=sport_id)}
    wanted = (imported & set(tids)) if tids else imported
    rows = store.list_events(con, start_ms, end_ms, sorted(wanted or imported) or None, sport_id=sport_id)
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in rows])
    full = {r["event_id"] for r in con.execute("SELECT event_id FROM events WHERE full_at IS NOT NULL")}
    rows = reasoning.dedupe_by_game([g for g in rows if g["event_id"] in full and g["event_id"] not in blocked])
    ids = [g["event_id"] for g in rows]
    if mids:
        ids = _having(con, ids, mids)
        rows = [g for g in rows if g["event_id"] in ids]
        from . import basketball, markets
        families = basketball.FAMILIES if is_bb else markets.FAMILIES
    else:
        families = families or (["lines", "totals"] if is_bb else ["goals"])
    from . import bet_types
    typed = bet_types.load(con, ids, types if isinstance(types, dict) else None) if types and not mids else None
    priced = store.load_picks(con, ids, list(families)) if ids and typed is None else {}
    now, out = int(time.time() * 1000), []
    for g in rows:
        eid, held, cands = g["event_id"], {}, []
        options = {label: v for label, v in (priced.get(eid) or {}).items() if not mids or str(v.get("mid")) in mids}
        if mids:                                        # what the app has no wording for comes straight from SportyBet's own names
            known = {(str(v.get("mid")), v.get("spec") or "", str(v.get("oid"))) for v in options.values()}
            ev = (store.get_event(con, eid) or ({},))[0]
            options.update({v["label"]: v for k, v in raw_options(ev, mids).items() if k not in known and v["label"] not in options})
        for label, v in [(v["label"], v) for v in typed[eid]] if typed is not None else options.items():
            if v.get("cond") or not v.get("ret") or v.get("prob") is None:
                continue
            why = gate.check({"odds": v["odds"], "prob": v["prob"], "push": v.get("push_prob"), "start_ms": g.get("start_ms")}, now,
                             v.get("mkt_at") or g.get("saved_at"))
            if why:
                held[why] = held.get(why, 0) + 1
                continue
            c = _candidate(g, eid, label, v)
            c["move"], c["type"] = None, v.get("type")
            cands.append(c)
        cands.sort(key=lambda c: (c["cost"], -c["prob"]))
        state = today.stats_state(con, g)[0]
        for c in cands:
            c["basis"] = "prices and stats" if state == "found" else "prices only"
        out.append(({**g, "held": held, "refused": [], "stats": state}, cands))
    from . import outside
    return outside.apply(con, out, is_bb)


def shortlist(inside, mode="cost", k=K):
    """The bets of one game a supervisor may choose from, the program's own first. Each is a different bet: of one sold under several
    names only the best paid copy is kept, which is the cheapest one, so it comes first here."""
    inside = sorted(inside, key=lambda c: (c["cost"], -c["prob"]))
    out, seen = [], []
    for c in inside:
        if out and c["cost"] > out[0]["cost"] + CLOSE + 1e-9:
            break
        bet = None if c.get("raw") else _bet(c["label"], c)
        if bet is None and not c.get("raw") and c.get("family") == "goals":
            continue                                    # a goals bet that cannot be read into scores is not offered
        if bet is not None and any(bet == b and c["family"] == f for b, f in seen):
            continue
        seen.append((bet, c["family"]))
        out.append(c)
        if len(out) >= k * 3:
            break
    if mode == "safe":
        out.sort(key=lambda c: -c["prob"])
    elif mode == "pays":
        out.sort(key=lambda c: -c["odds"])
    return out[:k]


DEARER = 2.0            # a bet that costs this much more per 100 than the game's cheapest needs a reason from the sheet (llm._trust_rules)


def one_of_each_type(inside):
    """The best priced bet of every type of bet in a game, cheapest first: what the AI chooses from. With fewer than three types, other bets
    close to the cheapest fill the list. A type that is too dear (bet_types.CEILING) sits out, unless the whole game is."""
    from . import bet_types, outside
    best = lambda c: (outside.rank(c), c["cost"], -c["prob"])      # a bet the outside price backs goes before one that only looks cheap on SportyBet's own numbers
    out, seen = [], set()
    inside = [c for c in inside if c["cost"] <= bet_types.CEILING] or inside
    for c in sorted(inside, key=best):
        if c["type"] not in seen:
            seen.add(c["type"])
            out.append(c)
    if len(out) < 3:
        out += [c for c in shortlist(inside) if all(c["label"] != o["label"] for o in out)][:3 - len(out)]
    return sorted(out, key=best)


EACH = 2                # games the Markets page shows for a type of bet when nothing is ticked


def best_of_types(inside):
    """[(game, up to 3 bets of one type)]: for every type of bet the EACH games with its best priced bet. A game is used once."""
    from . import bet_types, outside
    best, by, used, out = lambda c: (outside.rank(c), c["cost"], -c["prob"]), {}, set(), []
    for g, x in inside:
        for t in {c["type"] for c in x if c.get("type")}:
            mine = sorted((c for c in x if c["type"] == t and c["cost"] <= bet_types.CEILING), key=best)
            if mine:
                by.setdefault(t, []).append((g, mine))
    for t in by:
        by[t].sort(key=lambda p: best(p[1][0]))
    for _ in range(EACH):
        for t in sorted(by, key=lambda t: len(by[t])):               # the type with the fewest games chooses first
            got = next((p for p in by[t] if p[0]["event_id"] not in used), None)
            if got:
                used.add(got[0]["event_id"])
                out.append((got[0], got[1][:3]))
    return sorted(out, key=lambda p: p[1][0]["cost"])


def plan(rows, mode, f):
    """([(game, bets)], games left out for their price): every game with a bet inside the filters, the best priced first. There is no number to reach and none to stop
    at. f["good"]: a game whose every bet costs more than bet_types.CEILING is left out. f["show"]: only the first so many (a swap needs one). With total odds asked for, the likeliest set of bets that reaches
    them leads; at the same total odds the likeliest set is also the cheapest."""
    from . import bet_types, choice
    inside, dear = [], 0
    for g, cands in rows:
        x = choice.blend(g["event_id"], [c for c in cands if choice.fits(c, f)], f)
        if f.get("good") and x and x[0].get("type") and all(c["cost"] > bet_types.CEILING for c in x):
            dear += 1
            continue
        inside.append((g, x))
    if f.get("each"):
        return best_of_types(inside), dear
    aim = {}
    if f.get("goal"):
        got = target.best_for_odds([x for _, x in inside], f["goal"]) or []
        aim = {c["event_id"]: c for c in got}
    out = []
    for g, x in inside:
        want = aim.get(g["event_id"])
        if want:
            o = [want] + [c for c in shortlist(x, mode) if c is not want and c["odds"] >= want["odds"] * 0.98 and c["prob"] >= want["prob"] - 0.03][:K - 1]
        elif x and x[0].get("type"):
            o = one_of_each_type(x)
        else:
            o = shortlist(x, mode)
        if o:
            out.append((g, o))
    lead = {"safe": lambda c: -c["prob"], "pays": lambda c: -c["odds"]}.get(mode, lambda c: c["cost"])
    out.sort(key=lambda x: (x[0]["event_id"] not in aim, lead(x[1][0])))
    return out[:max(f["show"], len(aim))] if f.get("show") else out, dear


# ---------- every kind of market ----------
def save_kinds(con, ev, saved_at):
    """One row for each kind of market in this game: its name, SportyBet's own group, and what its cheapest bet at 1.20 or more costs."""
    kinds = {}
    for m in ev.get("markets") or []:
        kinds.setdefault(str(m.get("id")), (market_name(m), m.get("group") or "Other"))
    best = {}
    known = {(str(r["mid"]), r["spec"] or "", str(r["oid"])): r["ret"] for r in con.execute(
        "SELECT mid, spec, oid, MAX(ret) AS ret FROM picks WHERE event_id=? AND ret IS NOT NULL GROUP BY mid, spec, oid", (ev["eventId"],))}
    for key, v in raw_options(ev).items():               # where the app can read the bet, it knows the refund too
        mid, c = key[0], 100 * (1 - known.get(key, v["ret"]))
        n, low = best.get(mid, (0, None))
        best[mid] = (n + 1, c if v["odds"] >= 1.20 and (low is None or c < low) else low)
    from . import guide
    guide.save_rules(con, ev)
    con.execute("DELETE FROM market_kinds WHERE event_id=?", (ev["eventId"],))
    con.executemany("INSERT INTO market_kinds VALUES(?,?,?,?,?,?)", [(ev["eventId"], mid, *kinds[mid], best[mid][1], saved_at) for mid in best])
    from . import bet_types
    bet_types.save(con, ev, saved_at)


def _ensure_kinds(con, ids):
    """Games saved by an older version get their list of markets the first time it is asked for."""
    have = {r["event_id"]: r["saved_at"] for r in con.execute("SELECT event_id, MAX(saved_at) AS saved_at FROM market_kinds GROUP BY event_id")}
    todo = [e for e in ids if e not in have]
    for e in todo:
        row = store.get_event(con, e)
        if row:
            store.ensure_picks(con, [e])
            save_kinds(con, row[0], row[1])
    if todo:
        con.commit()


def _having(con, ids, mids):
    _ensure_kinds(con, ids)
    marks = ",".join("?" * len(mids))
    got = {r["event_id"] for r in con.execute(f"SELECT DISTINCT event_id FROM market_kinds WHERE mid IN ({marks})", list(mids))}
    return [e for e in ids if e in got]


GROUPS = ["Main", "Goals", "Points", "Match", "Teams", "Half", "Quarters", "Combo", "Corners", "Bookings", "Minutes", "Players", "Stats", "Team Stats", "Specials"]


def kinds(con, sport, start_ms, end_ms, tids=None):
    """What the Markets page lists: [(group, [{mid, name, games, cost}])] over the fetched games that have not started."""
    sport_id = "sr:sport:2" if sport == "bb" else "sr:sport:1"
    q, args = "SELECT event_id, tournament_id FROM events WHERE COALESCE(sport_id, 'sr:sport:1')=? AND start_ms>? AND start_ms<? AND full_at IS NOT NULL", [sport_id, start_ms, end_ms]
    ids = [r["event_id"] for r in con.execute(q, args) if not tids or r["tournament_id"] in tids]
    _ensure_kinds(con, ids)
    ids, by = set(ids), {}
    for r in con.execute("SELECT * FROM market_kinds"):
        if r["event_id"] not in ids:
            continue
        k = by.setdefault(r["mid"], {"mid": r["mid"], "name": r["name"], "group": r["grp"], "games": 0, "cost": None})
        k["games"] += 1
        if r["cost"] is not None and (k["cost"] is None or r["cost"] < k["cost"]):
            k["cost"] = r["cost"]
    groups = {}
    for k in by.values():
        groups.setdefault(k["group"], []).append(k)
    order = lambda g: (GROUPS.index(g) if g in GROUPS else len(GROUPS), g)
    return [(g, sorted(groups[g], key=lambda k: (-k["games"], k["cost"] if k["cost"] is not None else 99, k["name"]))) for g in sorted(groups, key=order)], len(ids)


# ---------- the same bet under another name ----------
def _twin(label, now, priced):
    """(label, bet) of the best paid copy of this bet among a game's bets of the same family, or None. Same bet: it wins and is refunded
    on exactly the same scores, and SportyBet states the same chance for both."""
    mine = None if now.get("raw") else _bet(label, now)
    best = None
    for other, v in priced.items() if mine is not None else ():
        if v["odds"] > (best[1]["odds"] if best else now["odds"] * 1.001) and not v.get("cond") and abs(v["prob"] - now["prob"]) <= SAME_CHANCE \
                and _bet(other, v) == mine:
            best = other, v
    return best


def better_copy(con, sel):
    """The same bet sold under another name at better odds, as {label, odds, prob, sel, was}, or None."""
    now = store.find_picks(con, [sel])[0]
    if not now or not now.get("mid") or now.get("raw"):
        return None
    got = _twin(now["label"], now, store.load_picks(con, [sel["eventId"]], [now["family"]])[sel["eventId"]])
    if not got:
        return None
    label, v = got
    return {"label": label, "odds": v["odds"], "prob": v["prob"], "was": now["odds"],
            "sel": {"eventId": sel["eventId"], "marketId": v["mid"], "specifier": v.get("spec") or "", "outcomeId": v["oid"]}}


def swap_copies(con, rows, f):
    """A Markets search: every bet inside the filters that SportyBet also sells under another name at better odds becomes that copy,
    before anything is ranked."""
    from . import choice
    out = []
    for g, cands in rows:
        eid, known, new = g["event_id"], {}, []
        for c in cands:
            fam = c["family"]
            if c["raw"] or not choice.fits(c, f):
                new.append(c)
                continue
            if fam not in known:
                known[fam] = store.load_picks(con, [eid], [fam])[eid]
            got = _twin(c["label"], c, known[fam])
            if got:
                t = _candidate(g, eid, *got)
                c = {**c, **{k: t[k] for k in ("label", "odds", "prob", "push", "mid", "spec", "odesc", "adjusted", "cost", "score", "sel")},
                     "copy_of": c["label"], "copy_odds": c["odds"]}
            new.append(c)
        out.append((g, sorted(new, key=lambda c: (c["cost"], -c["prob"]))))
    return out
