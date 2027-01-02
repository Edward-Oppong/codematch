"""Every bet of a game sorted into a type a person knows: who wins, goals, halves, corners, players and so on.

Cheapest first over all bets kept giving the same bet in every game, because SportyBet takes its smallest cut on the same few markets. So each
type puts forward its own best bet, and the AI chooses the type that suits the game (Eddie, 29 Dec 2026).

save(): the best bets of each type, kept when a game is saved, so a page never has to read a whole game again.
remember(): one bet of each type for every game, shown or not. record.by_type() settles them, which shows in time which types pay back more.
"""
import re
import time

from .. import store

NAMES = {"result": "Who wins", "goals": "Goals", "team_goals": "Goals of one team", "halves": "One half", "corners": "Corners", "cards": "Cards",
         "team_stats": "Team stats", "combos": "Combo", "timing": "By the minute", "players": "Players",
         "points": "Points", "team_points": "Points of one team", "quarters": "Quarters", "specials": "Specials"}
UNSEEN = ("players", "team_stats", "timing")       # no score says how these ended, so he marks them himself: on Value Singles and Markets since 2 Jan 2027 (Eddie), not in slips the app has to follow (f["scored"])
CEILING = 7.0           # a type whose best bet costs more than this per 100 sits the game out
SURE = 0.60             # what remember() keeps wins at least this often, like the page at its start
EDGES = (1.01, 1.04, 1.08, 1.15, 1.2, 1.3, 1.4, 1.5, 1.65, 1.8, 2.0, 2.5, 3.0, 4.0, 6.0, 10.0, 50.0)
KEEP = 4                # bets kept of one type between two of these odds
_HALF = re.compile(r"\b(1st|2nd|first|second|both|either|scoring) (h|half|halves)\b|\bHT\b|\b[12]H\b|halftime", re.I)
_RESULT = re.compile(r"1x2|double chance|no bet|\bdnb\b|handicap|winning margin|win marg|to lead by|^winner|overtime\b.*\?|will there be overtime", re.I)
_ONE_TEAM = re.compile(r"^(home|away|competitor[12])\b|- (home|away)\b|\b(home|away) team\b", re.I)


def kind(basketball, name, group):
    """The type of one kind of market, from SportyBet's own name and group."""
    name, group = name or "", group or ""
    if group == "Players" or name.lower().startswith("player "):
        return "players"
    if group == "Combo" or "&" in name or re.search(r" or (?!more)", name.lower()):
        return "combos"
    if basketball:
        if group == "Quarters" or "quarter" in name.lower():
            return "quarters"
        if group == "Half" or _HALF.search(name):
            return "halves"
        if group in ("Stats", "Team Stats"):
            return "team_stats"
        if group == "Specials":
            return "specials"
        if _RESULT.search(name) and "over/under" not in name.lower():
            return "result"
        return "team_points" if _ONE_TEAM.search(name) else "points"
    if group in ("Corners", "Bookings"):
        return "corners" if group == "Corners" else "cards"
    if group == "Minutes" or re.search(r"\b(min|mins|minutes)\b", name, re.I):
        return "timing"
    if group in ("Match", "Teams") or re.search(r"\b(shots?|offsides?|fouls|tackles|throw|goal kicks)\b", name, re.I):
        return "team_stats"
    if group == "Half" or _HALF.search(name):
        return "halves"
    if _RESULT.search(name):
        return "result"
    return "team_goals" if _ONE_TEAM.search(name) else "goals"


def _band(odds):
    return sum(odds >= e for e in EDGES)


def save(con, ev, saved_at):
    """The best priced bets of each type in this game, over the whole range of odds, so any odds range or chance asked for finds its own."""
    from . import ranking
    bb = ((ev.get("sport") or {}).get("id") or "") == "sr:sport:2"
    types = {str(m.get("id")): kind(bb, ranking.market_name(m), m.get("group")) for m in ev.get("markets") or []}
    known = {}
    for r in con.execute("SELECT mid, spec, oid, label, family, push_prob, ret, cond FROM picks WHERE event_id=?", (ev["eventId"],)):
        k = (str(r["mid"]), r["spec"] or "", str(r["oid"]))
        if k not in known or (r["ret"] or 0) > (known[k]["ret"] or 0):
            known[k] = r
    bands = {}
    toss = {str(m.get("id")) for m in ev.get("markets") or [] if re.search(r"odd ?/ ?even", m.get("name") or "", re.I)}       # nothing speaks for either side
    for key, v in ranking.raw_options(ev).items():
        if key[0] in toss:
            continue
        r = known.get(key)
        if r and (r["cond"] or not r["ret"]):
            continue                                        # the app can read it, but not when the stake comes back: no honest cost
        if r:
            v = {**v, "label": r["label"], "family": r["family"], "push_prob": r["push_prob"] or 0.0, "ret": r["ret"], "raw": False}
            row = con.execute("SELECT prob FROM picks WHERE event_id=? AND label=?", (ev["eventId"], r["label"])).fetchone() if r["push_prob"] else None
            v["prob"] = row["prob"] if row else v["prob"]
        cost = 100 * (1 - v["ret"])
        if EDGES[0] <= v["odds"] < EDGES[-1]:
            bands.setdefault((types[key[0]], _band(v["odds"])), []).append((cost, v))
    rows = []
    for (t, _), got in bands.items():
        for cost, v in sorted(got, key=lambda x: (x[0], -x[1]["prob"]))[:KEEP]:
            rows.append((ev["eventId"], t, v["label"], v["family"], v["odds"], v["prob"], v["push_prob"], v["ret"], v["mid"], v["spec"], v["oid"], v["odesc"],
                         int(v["raw"]), v["mkt_at"], saved_at))
    con.execute("DELETE FROM type_bets WHERE event_id=?", (ev["eventId"],))
    con.executemany(f"INSERT INTO type_bets VALUES({','.join('?' * 15)})", rows or [(ev["eventId"], "", *[None] * 12, saved_at)])
    remember(con, ev, rows)


FILLED = "bets_from_101"         # set once the games of an older version have their bets below 1.15 too


def refill(path):
    """Games saved before v66 kept no bet under 1.15, so none that wins 9 times in 10. Work out the coming ones again, once, in the background."""
    from ..db import connect
    con, n = connect(path), 0
    try:
        if store.get_blob(con, FILLED):
            return 0
        for r in con.execute("SELECT event_id FROM events WHERE start_ms>? ORDER BY start_ms", (time.time() * 1000,)).fetchall():
            row = store.get_event(con, r["event_id"])
            if row:
                store.ensure_picks(con, [r["event_id"]])
                save(con, row[0], row[1])
                con.commit()
                n += 1
                time.sleep(0.05)
        store.put_blob(con, FILLED, "meta", {"n": n})
        con.commit()
    finally:
        con.close()
    return n


def remember(con, ev, rows):
    """One bet of each type for this game, the best priced one that wins often. A later save before kick-off replaces it."""
    if (ev.get("estimateStartTime") or 0) <= time.time() * 1000 or not str(ev["eventId"]).startswith("sr:match:"):
        return
    best = {}
    for r in rows:
        if r[4] >= 1.2 and r[5] >= SURE and 100 * (1 - r[7]) <= CEILING and (r[1] not in best or r[7] > best[r[1]][7]):
            best[r[1]] = r
    con.execute("DELETE FROM type_log WHERE event_id=?", (ev["eventId"],))
    con.executemany("INSERT INTO type_log VALUES(?,?,?,?,?,?,?,?,?)", [(ev["eventId"], t, r[2], r[4], r[5], r[8], r[9], r[11], int(time.time())) for t, r in best.items()])


def load(con, ids, near=None):
    """{event id: [bet]} of the kept bets. A game saved by an older version gets its bets the first time it is asked for.
    near: {"lo", "hi", "minp"} leaves out bets that cannot pass those filters, whatever an outside price says about their chance."""
    from . import outside
    extra, args = ("", []) if not near else (" AND odds>=? AND odds<=? AND prob>=?", [near["lo"] - 1e-6, near["hi"] + 1e-6, near["minp"] / 100 - outside.WRONG_GAME - 0.01])
    have = {r["event_id"] for r in con.execute("SELECT DISTINCT event_id FROM type_bets")}
    todo = [e for e in ids if e not in have]
    for e in todo:
        row = store.get_event(con, e)
        if row:
            store.ensure_picks(con, [e])
            save(con, row[0], row[1])
    if todo:
        con.commit()
    out = {e: [] for e in ids}
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        for r in con.execute(f"SELECT * FROM type_bets WHERE type<>'' AND event_id IN ({','.join('?' * len(part))}){extra}", [*part, *args]):
            out[r["event_id"]].append({**dict(r), "raw": bool(r["raw"])})
    return out


def of_market(con, event_id, mid):
    r = con.execute("SELECT type FROM type_bets WHERE event_id=? AND mid=? LIMIT 1", (event_id, str(mid))).fetchone()
    if r:
        return r["type"]
    r = con.execute("SELECT k.name, k.grp, e.sport_id FROM market_kinds k JOIN events e ON e.event_id=k.event_id WHERE k.event_id=? AND k.mid=?", (event_id, str(mid))).fetchone()
    return kind(r["sport_id"] == "sr:sport:2", r["name"], r["grp"]) if r else None


def spread(chosen, shown):
    """The page is varied: when more than a quarter of the picks would be of one type, later games take another bet of theirs, if it is of a type
    the page holds less of. chosen: [(bet, [other bets it may give way to, best first])] in the order of the page. A bet that took over is marked 'second'."""
    limit, n, out = max(2, shown // 4), {}, []
    for first, others in chosen:
        t = first.get("type")
        if t and shown >= 8 and n.get(t, 0) >= limit:
            other = min(others, key=lambda o: n.get(o.get("type"), 0), default=None)       # the rarest type on the page so far
            if other and n.get(other.get("type"), 0) < n[t]:
                first, t = {**other, "second": True}, other.get("type")
        n[t] = n.get(t, 0) + 1
        out.append(first)
    return out
