"""Everything the app saves: games, booking codes, price history, and a few stored responses."""
from collections import defaultdict
import json
import time

from .analysis import markets
from .db import pack, unpack
from .sources.sportybet.parse import event_info


# ---------- stored responses (league lists, directory, blocked games) ----------
def put_blob(con, key, kind, obj, n=0, name=""):
    con.execute("INSERT OR REPLACE INTO blobs VALUES(?,?,?,?,?,?)",
                (key, kind, int(time.time()), n, name, json.dumps(obj)))
    con.commit()


def get_blob(con, key):
    r = con.execute("SELECT body, saved_at, n FROM blobs WHERE key=?", (key,)).fetchone()
    return (json.loads(r["body"]), r["saved_at"], r["n"]) if r else None


def unread_samples(con):
    """One example per kind of stats answer that could not be read, newest first, for Settings."""
    out = []
    for r in con.execute("SELECT body FROM blobs WHERE key LIKE 'sr_sample:%' ORDER BY saved_at DESC LIMIT 12"):
        try:
            out.append(json.loads(r["body"]))
        except ValueError:
            pass
    return out


def banned_ids(con):
    r = get_blob(con, "banned")
    return set(r[0]) if r else set()


def directory(con, sport_id="sr:sport:1"):
    key = "directory" if sport_id == "sr:sport:1" else f"directory:{sport_id}"
    r = get_blob(con, key)
    return (r[0], r[1]) if r else (None, None)


def new_leagues(con, sport_id="sr:sport:1"):
    """Tournament ids that appeared in the league list at its last refresh."""
    key = "directory_new" if sport_id == "sr:sport:1" else f"directory_new:{sport_id}"
    r = get_blob(con, key)
    return set(r[0]) if r else set()


def outrights_directory(con, sport_id="sr:sport:2"):
    """Season outright tournaments imported for a sport (e.g. from outrightEvents?sportId=sr:sport:2)."""
    r = get_blob(con, f"outrights:{sport_id}")
    if not r:
        return [], [], None
    data, saved_at, _ = r
    return data.get("tournaments") or [], data.get("categories") or [], saved_at


def _priced_by_family(ev):
    if ((ev.get("sport") or {}).get("id") or "sr:sport:1") == "sr:sport:2":
        from .analysis import basketball
        return {fam: basketball.build_priced(ev, fam) for fam in basketball.FAMILIES}
    return {fam: markets.build_priced(ev, fam) for fam in markets.FAMILIES}


# ---------- games ----------
LEFT_OUT = "Left out"


def _mkey(m):
    """One market's identity inside a game: its id and specifier."""
    return (str(m.get("id")), m.get("specifier") or "")


def incomplete_reason(ev, info=None):
    """Why a game can't be saved, or None. A game with no odds can't be priced, and one with no kick-off time can't
    be told apart from one that has started, so neither is kept."""
    if not ev.get("eventId"):
        return "no game id"
    if not ev.get("markets"):
        return "no odds in this copy"
    info = info or event_info(ev, None)
    if not info.get("start_ms"):
        return "no kick-off time"
    return None


def _merged(old_body, old_saved_at, ev, ts):
    """A newer copy with fewer markets (a league fetch) over an older fuller one: the markets in the newer copy
    take its prices and fetch time, the others stay as they were with the time they were fetched."""
    new_markets = [{**m, "_at": ts} for m in ev.get("markets") or []]
    have = {_mkey(m) for m in new_markets}
    kept = [m if m.get("_at") else {**m, "_at": old_saved_at}
            for m in old_body.get("markets") or [] if _mkey(m) not in have]
    fresh = {k: v for k, v in ev.items() if k != "markets"}
    return {**old_body, **fresh, "markets": new_markets + kept}, len(new_markets), len(kept)


FULL_SHARE = 0.6        # a game's own page must bring at least this share of the markets the calendar counted


def save_event(con, ev, league=None, saved_at=None, history=True, commit=True, full=False):
    """Save one game. A game with no odds or no kick-off time is left out (the message starts with LEFT_OUT).
    A newer copy with fewer markets refreshes the markets it has and keeps the rest of the older copy, each market
    with the time its price was fetched; every price still goes into the history. full: this is the game's own page,
    which holds every market, however few that is."""
    info = event_info(ev, league)
    name = f'{info["home"]} v {info["away"]}'
    why = incomplete_reason(ev, info)
    if why:
        return f"{LEFT_OUT} {name}: {why}"
    ts = saved_at or int(time.time())
    n = len(ev.get("markets") or [])
    if full:                                 # SportyBet's own count moves a little as kick-off nears, so only a big gap means it came in part
        from .fixtures import listed_total
        full = n >= FULL_SHARE * listed_total(con, info["event_id"])
    ev = {**ev, "markets": [{**m, "_at": ts} for m in ev["markets"]]}
    sport_id = info.get("sport_id") or "sr:sport:1"
    priced = _priced_by_family(ev)
    if not con.in_transaction:               # take the turn to write now: read first and write later loses to a game saved in between
        con.execute("BEGIN IMMEDIATE")
    if history:
        record_history(con, ev, ts, priced)
    old = con.execute("SELECT n_markets, saved_at, body, full_at FROM events WHERE event_id=?", (info["event_id"],)).fetchone()
    if old and old["n_markets"] > n:
        ev, n_new, n_old = _merged(json.loads(unpack(old["body"])), old["saved_at"], ev, ts)
        info = event_info(ev, league)
        sport_id = info.get("sport_id") or sport_id
        priced = _priced_by_family(ev)
        msg = (f"{name}: prices refreshed for {n_new} markets, {n_old} others kept from the earlier copy "
               "(each keeps the time it was fetched)")
    else:
        msg = f"{name}: saved {n} markets"
    con.execute(
        """INSERT OR REPLACE INTO events(event_id, tournament_id, tournament, category, home, away,
                                          start_ms, n_markets, saved_at, body, sport_id, full_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (info["event_id"], info["tournament_id"], info["tournament"], info["category"], info["home"],
         info["away"], info["start_ms"], len(ev["markets"]), ts, pack(json.dumps(ev)), sport_id,
         ts if full else (old["full_at"] if old else None)))
    save_picks(con, ev, priced, ts)
    from .analysis import ranking
    ranking.save_kinds(con, ev, ts)
    if commit:
        con.commit()
    return msg


def get_event(con, event_id):
    """(game dict, saved_at, number of markets) or None."""
    r = con.execute("SELECT body, saved_at, n_markets FROM events WHERE event_id=?", (event_id,)).fetchone()
    return (json.loads(unpack(r["body"])), r["saved_at"], r["n_markets"]) if r else None


def list_events(con, start_ms=None, end_ms=None, tournament_ids=None, q=None, with_body=False, sport_id=None):
    cols = "*" if with_body else "event_id, tournament_id, tournament, category, home, away, start_ms, n_markets, saved_at, COALESCE(sport_id, 'sr:sport:1') AS sport_id"
    sql, args = f"SELECT {cols} FROM events WHERE 1=1", []
    if sport_id == "sr:sport:1":
        sql += " AND (sport_id = 'sr:sport:1' OR sport_id IS NULL)"
    elif sport_id:
        sql += " AND sport_id = ?"
        args.append(sport_id)
    if start_ms is not None:
        sql += " AND start_ms >= ?"
        args.append(start_ms)
    if end_ms is not None:
        sql += " AND start_ms < ?"
        args.append(end_ms)
    if tournament_ids:
        sql += f" AND tournament_id IN ({','.join('?' * len(tournament_ids))})"
        args += list(tournament_ids)
    if q:
        sql += " AND (home LIKE ? OR away LIKE ? OR tournament LIKE ?)"
        args += [f"%{q}%"] * 3
    rows = [dict(r) for r in con.execute(sql + " ORDER BY start_ms, home", args)]
    if with_body:
        for r in rows:
            r["ev"] = json.loads(unpack(r.pop("body")))
    return rows


# ---------- each game's picks, priced once at import ----------
# Leagues and target odds only need each pick's odds, chance and SportyBet ids. Reading those from rows is much faster
# than loading the whole saved game (often over 1 MB) and working out every market again on each page view.
PICK_COLS = ("family", "label", "odds", "prob", "ret", "push", "cond", "push_prob", "refund_on", "mid", "spec", "oid",
             "odesc", "bkey", "cat", "side", "bname", "prob_ok", "mkt_kept", "mkt_at")


def save_picks(con, ev, priced_by_family, saved_at):
    """Save one game's priced picks, each with its bet type (for the screener), whether SportyBet's probability
    for it can be relied on, and its whole market's margin when that can be worked out."""
    from .analysis import bettypes
    event_id = ev["eventId"]
    home, away = ev.get("homeTeamName") or "", ev.get("awayTeamName") or ""
    is_bb = ((ev.get("sport") or {}).get("id") or "sr:sport:1") == "sr:sport:2"
    classifier = bettypes.classify_basketball if is_bb else bettypes.classify
    checks = bettypes.market_checks(ev)
    fetched = {_mkey(m): m.get("_at") for m in ev.get("markets") or []}     # when each market's price was fetched
    rows = []
    for fam, priced in priced_by_family.items():
        for label, v in priced.items():
            cat, key, side, name = classifier(label, home, away)
            reliable, kept = checks.get((v["mid"], v["spec"]), (False, None))
            reliable = reliable and not v.get("cond") and v.get("prob") is not None and 0 < v["prob"] < 1
            rows.append((event_id, fam, label, v["odds"], v["prob"], v["ret"], 1 if v.get("push") else 0,
                         1 if v.get("cond") else 0, v.get("push_prob"), v.get("refund_on"), v["mid"], v["spec"],
                         v.get("oid"), v.get("desc"), key, cat, side, name, 1 if reliable else 0, kept,
                         fetched.get((str(v["mid"]), v["spec"] or "")) or saved_at))
    con.execute("DELETE FROM picks WHERE event_id=?", (event_id,))
    con.executemany(f"INSERT INTO picks(event_id, {', '.join(PICK_COLS)}) VALUES(?,{','.join('?' * len(PICK_COLS))})",
                    rows)
    con.execute("INSERT OR REPLACE INTO priced_at VALUES(?,?,?)", (event_id, saved_at, 1 if ev.get("banned") else 0))


def ensure_picks(con, event_ids):
    """Price any of these games not priced since they were last saved (games saved by an older version of the
    app, the first time they're viewed). Returns the ids SportyBet marked as blocked."""
    if not event_ids:
        return set()
    done, banned = {}, set()
    for chunk in _chunks(list(event_ids)):
        q = f"""SELECT e.event_id, e.saved_at, p.saved_at AS priced, p.banned FROM events e
                LEFT JOIN priced_at p ON p.event_id = e.event_id WHERE e.event_id IN ({','.join('?' * len(chunk))})"""
        for r in con.execute(q, chunk):
            done[r["event_id"]] = r["priced"] == r["saved_at"]
            if r["banned"]:
                banned.add(r["event_id"])
    todo = [e for e, ok in done.items() if not ok]
    for eid in todo:
        row = get_event(con, eid)
        if not row:
            continue
        ev, saved_at, _ = row
        save_picks(con, ev, _priced_by_family(ev), saved_at)
        if ev.get("banned"):
            banned.add(eid)
    if todo:
        con.commit()
    return banned


def load_picks(con, event_ids, families, minp=0.0, maxp=1.0, mino=1.0, maxo=1000.0):
    """{event id: {label: pick}} for these games, only picks in these families and inside the chance and odds
    window. Each pick has the same keys build_priced gives, apart from the win / refund masks."""
    out = {e: {} for e in event_ids}
    fams = list(families)
    names = {}
    for chunk in _chunks(list(event_ids)):
        q = f"SELECT event_id, home, away FROM events WHERE event_id IN ({','.join('?' * len(chunk))})"
        names.update((r["event_id"], (r["home"], r["away"])) for r in con.execute(q, chunk))
    for chunk in _chunks(list(event_ids), 900 - len(fams)):
        q = f"""SELECT event_id, {', '.join(PICK_COLS)} FROM picks
                WHERE event_id IN ({','.join('?' * len(chunk))}) AND family IN ({','.join('?' * len(fams))})
                  AND prob >= ? AND prob <= ? AND odds >= ? AND odds < ?"""
        for r in con.execute(q, [*chunk, *fams, minp - 1e-12, maxp + 1e-12, mino, maxo]):
            v = dict(r)
            eid = v.pop("event_id")
            v["team_names"] = names.get(eid)    # outcome text such as "Arsenal/draw" needs them
            out[eid][v["label"]] = v
    return out


def find_picks(con, sels):
    """For SportyBet selections [{eventId, marketId, specifier, outcomeId}], each one's saved pick (label, odds,
    chance) and when its game was priced, or None when the game isn't saved or the pick isn't on offer in it."""
    out = []
    for s_ in sels:
        r = con.execute("""SELECT p.label, p.odds, p.prob, p.ret, p.push, p.push_prob, p.family, p.mid, p.spec, p.oid, p.odesc, a.saved_at FROM picks p
                           JOIN priced_at a ON a.event_id = p.event_id
                           WHERE p.event_id=? AND p.mid=? AND p.spec=? AND p.oid=?""",
                        (s_["eventId"], s_["marketId"], s_.get("specifier") or "", s_["outcomeId"])).fetchone()
        out.append(dict(r) if r else _raw_pick(con, s_))
    return out


def _raw_pick(con, s_):
    """A bet the app has no wording for (a player market, say), read from the game itself, or None."""
    from .analysis import ranking
    if not con.execute("SELECT 1 FROM events WHERE event_id=? AND body IS NOT NULL", (s_["eventId"],)).fetchone():
        return None
    row = get_event(con, s_["eventId"])
    v = ranking.raw_options(row[0], {str(s_["marketId"])}).get((str(s_["marketId"]), s_.get("specifier") or "", str(s_["outcomeId"])))
    return {**v, "push": 1 if v["push_prob"] else 0, "saved_at": row[1]} if v else None


def _id_table(con, event_ids, name="sel_ids"):
    """Put these game ids in a temporary table to join on (no limit on how many). Filling it opens a transaction, and
    a page that keeps one open is stuck on an old view of the database: its next save then fails at once with
    'database is locked' if a fetch or a review saved anything meanwhile. So it is closed here, unless the caller
    already had one of its own."""
    mine = not con.in_transaction
    con.execute(f"CREATE TEMP TABLE IF NOT EXISTS {name}(event_id TEXT PRIMARY KEY)")
    con.execute(f"DELETE FROM {name}")
    con.executemany(f"INSERT OR IGNORE INTO {name} VALUES(?)", [(i,) for i in event_ids])
    if mine:
        con.commit()


def bet_types(con, event_ids):
    """Every bet type in these games, for the screener: [{cat, bkey, bname, games, reliable}], where games is how
    many games offer it and reliable how many of its picks have a probability that can be relied on."""
    if not event_ids:
        return []
    _id_table(con, event_ids)
    return [dict(r) for r in con.execute("""
        SELECT p.cat, p.bkey, MAX(p.bname) AS bname, COUNT(DISTINCT p.event_id) AS games, SUM(p.prob_ok) AS reliable
        FROM picks p JOIN sel_ids s ON s.event_id = p.event_id GROUP BY p.bkey""")]


def screen_picks(con, event_ids, keys, mino=1.0, maxo=1000.0):
    """The picks of these bet types in these games, inside the odds window, with each game's teams and kick-off."""
    if not event_ids or not keys:
        return []
    _id_table(con, event_ids)
    q = f"""SELECT p.*, e.home, e.away, e.start_ms, e.tournament, e.category, e.saved_at, e.n_markets
            FROM picks p JOIN sel_ids s ON s.event_id = p.event_id JOIN events e ON e.event_id = p.event_id
            WHERE p.bkey IN ({','.join('?' * len(keys))}) AND p.odds >= ? AND p.odds <= ?"""
    return [dict(r) for r in con.execute(q, [*keys, mino, maxo])]


def steam_movers(con, event_ids, min_pct=2.0, direction="all", limit=100):
    """Find picks in the given games where the current odds differ from the earliest recorded odds in history.
    direction: 'steam' (odds shortened / dropped), 'drift' (odds lengthened / rose), or 'all'."""
    if not event_ids:
        return []
    _id_table(con, event_ids)
    q = """
    SELECT p.*, e.home, e.away, e.start_ms, e.tournament, e.category,
           f.first_odds, f.first_prob, f.first_ts,
           ((p.odds - f.first_odds) / f.first_odds) * 100.0 AS move_pct
    FROM picks p
    JOIN sel_ids s ON s.event_id = p.event_id
    JOIN events e ON e.event_id = p.event_id
    JOIN (
        SELECT h.event_id, h.label, h.odds AS first_odds, h.prob AS first_prob, h.ts AS first_ts
        FROM history h
        JOIN (
            SELECT event_id, label, MIN(ts) AS min_ts
            FROM history
            GROUP BY event_id, label
        ) m ON h.event_id = m.event_id AND h.label = m.label AND h.ts = m.min_ts
    ) f ON f.event_id = p.event_id AND f.label = p.label
    WHERE p.prob_ok = 1 AND p.cond = 0 AND ABS((p.odds - f.first_odds) / f.first_odds) * 100.0 >= ?
    """
    args = [min_pct]
    if direction == "steam":
        q += " AND p.odds < f.first_odds"
    elif direction == "drift":
        q += " AND p.odds > f.first_odds"
    q += " ORDER BY ABS(move_pct) DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in con.execute(q, args)]


def steam_map(con, event_ids):
    """Return {(event_id, label): move_pct} for picks whose odds have moved since first import."""
    if not event_ids:
        return {}
    _id_table(con, event_ids)
    q = """
    SELECT p.event_id, p.label, ((p.odds - f.first_odds) / f.first_odds) * 100.0 AS move_pct
    FROM picks p
    JOIN sel_ids s ON s.event_id = p.event_id
    JOIN (
        SELECT h.event_id, h.label, h.odds AS first_odds
        FROM history h
        JOIN (
            SELECT event_id, label, MIN(ts) AS min_ts FROM history WHERE event_id IN (SELECT event_id FROM sel_ids) GROUP BY event_id, label
        ) m ON h.event_id = m.event_id AND h.label = m.label AND h.ts = m.min_ts
    ) f ON f.event_id = p.event_id AND f.label = p.label
    WHERE p.prob_ok = 1 AND p.cond = 0 AND f.first_odds > 0 AND ABS(p.odds - f.first_odds) > 1e-6
    """
    return {(r["event_id"], r["label"]): round(r["move_pct"], 2) for r in con.execute(q)}


def consensus_counts(con, event_ids):
    """Return {(event_id, market_lower, pick_lower): n_codes} across all saved/hub codes for these games."""
    if not event_ids:
        return {}
    _id_table(con, event_ids)
    q = """
    SELECT s.event_id, LOWER(s.market) AS mkt, LOWER(s.pick) AS pck, COUNT(DISTINCT s.code) AS n
    FROM selections s
    JOIN sel_ids i ON i.event_id = s.event_id
    GROUP BY s.event_id, LOWER(s.market), LOWER(s.pick)
    HAVING n >= 2
    """
    return {(r["event_id"], r["mkt"], r["pck"]): r["n"] for r in con.execute(q)}


def margins(con, event_ids, by="market"):
    """How much SportyBet keeps (1 minus the return) on average, over the saved picks of these games, grouped by
    market (family and market name) or by league and family, split by odds zone. Picks whose return couldn't be
    worked out (refund picks without a priced refund result) are left out."""
    from .analysis.picks import ZONES
    if not event_ids:
        return []
    zone_cols = ", ".join(
        f"AVG(CASE WHEN p.odds >= {lo} AND p.odds < {hi} THEN 1 - p.ret END) AS z_{k}, "
        f"SUM(p.odds >= {lo} AND p.odds < {hi}) AS n_{k}" for k, _, lo, hi in ZONES)
    group = ("p.family, substr(p.label, 1, instr(p.label, ': ') - 1)" if by == "market"
             else "e.tournament_id, p.family")
    name = ("substr(p.label, 1, instr(p.label, ': ') - 1) AS market" if by == "market"
            else "MAX(e.category) AS category, MAX(e.tournament) AS tournament, e.tournament_id")
    ids = list(event_ids)
    _id_table(con, ids, "margin_ids")
    q = f"""SELECT p.family, {name}, COUNT(*) AS n, COUNT(DISTINCT p.event_id) AS games, AVG(1 - p.ret) AS kept,
                   {zone_cols}
            FROM picks p JOIN margin_ids m ON m.event_id = p.event_id JOIN events e ON e.event_id = p.event_id
            WHERE p.cond = 0 GROUP BY {group} ORDER BY kept"""
    return [dict(r) for r in con.execute(q)]


def families_of(con, event_ids):
    """{event id: set of families it has saved picks in}."""
    out = {}
    for chunk in _chunks(list(event_ids)):
        for r in con.execute(f"SELECT DISTINCT event_id, family FROM picks WHERE event_id IN ({','.join('?' * len(chunk))})",
                             chunk):
            out.setdefault(r["event_id"], set()).add(r["family"])
    return out


def game_names(con, event_ids):
    return {r["event_id"]: f'{r["home"]} v {r["away"]}' for r in con.execute(
        f"SELECT event_id, home, away FROM events WHERE event_id IN ({','.join('?' * len(event_ids))})",
        list(event_ids))} if event_ids else {}


def _chunks(xs, n=900):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def _forget_picks(con, ids):
    con.executemany("DELETE FROM picks WHERE event_id=?", [(i,) for i in ids])
    con.executemany("DELETE FROM priced_at WHERE event_id=?", [(i,) for i in ids])
    con.executemany("DELETE FROM market_kinds WHERE event_id=?", [(i,) for i in ids])
    con.executemany("DELETE FROM type_bets WHERE event_id=?", [(i,) for i in ids])
    con.executemany("DELETE FROM type_log WHERE event_id=?", [(i,) for i in ids])
    con.executemany("DELETE FROM outside_odds WHERE event_id=?", [(i,) for i in ids])


def imported_leagues(con, sport_id=None):
    where = "WHERE tournament_id IS NOT NULL"
    args = []
    if sport_id == "sr:sport:1":
        where += " AND (sport_id = 'sr:sport:1' OR sport_id IS NULL)"
    elif sport_id:
        where += " AND sport_id = ?"
        args.append(sport_id)
    return [dict(r) for r in con.execute(f"""
        SELECT tournament_id, MAX(tournament) AS tournament, MAX(category) AS category, COUNT(*) AS n,
               MIN(start_ms) AS first, MAX(start_ms) AS last, MAX(saved_at) AS saved_at,
               SUM(n_markets >= 100) AS n_full
        FROM events {where} GROUP BY tournament_id ORDER BY category, tournament""", args)]


def delete_events(con, before_ms=None):
    """Delete games (and their price history) that kicked off before before_ms, or every game when None."""
    where, args = ("WHERE start_ms < ?", (before_ms,)) if before_ms is not None else ("", ())
    ids = [r["event_id"] for r in con.execute(f"SELECT event_id FROM events {where}", args)]
    con.executemany("DELETE FROM history WHERE event_id=?", [(i,) for i in ids])
    _forget_picks(con, ids)
    con.execute(f"DELETE FROM events {where}", args)
    if before_ms is None:
        con.execute("DELETE FROM blobs WHERE kind='league'")
    con.commit()
    return len(ids)


def delete_event(con, event_id):
    """One game, with its price history and final score. Codes that contain it keep their legs."""
    con.execute("DELETE FROM history WHERE event_id=?", (event_id,))
    con.execute("DELETE FROM results WHERE event_id=?", (event_id,))
    _forget_picks(con, [event_id])
    n = con.execute("DELETE FROM events WHERE event_id=?", (event_id,)).rowcount
    con.commit()
    return n


def delete_league(con, tournament_id):
    """A league's games (with their history and scores) and the league itself."""
    ids = [r["event_id"] for r in con.execute("SELECT event_id FROM events WHERE tournament_id=?", (tournament_id,))]
    for t in ("history", "results"):
        con.executemany(f"DELETE FROM {t} WHERE event_id=?", [(i,) for i in ids])
    _forget_picks(con, ids)
    con.execute("DELETE FROM events WHERE tournament_id=?", (tournament_id,))
    con.execute("DELETE FROM blobs WHERE key=?", (f"league:{tournament_id}",))
    con.commit()
    return len(ids)


def delete_bet_record(con):
    """Every recorded bet, every hand-marked leg result and the Code Hub track record. Codes, games and settings
    stay."""
    n = con.execute("SELECT COUNT(*) FROM bets").fetchone()[0]
    con.execute("DELETE FROM bets")
    con.execute("DELETE FROM leg_results")
    con.execute("DELETE FROM hub_outcomes")
    con.commit()
    return n


DAY_MS = 86400000


def add_my_code(con, code, used=False):
    con.execute("INSERT OR IGNORE INTO my_codes VALUES(?,?,0)", (code, int(time.time())))
    if used:
        con.execute("UPDATE my_codes SET used=1 WHERE code=?", (code,))
    con.commit()


def _old(con, now_ms):
    """(games that are over with their score saved, or a week old, and still take room; codes whose games are all over and that are not his)."""
    games = [r["event_id"] for r in con.execute(
        "SELECT event_id FROM events WHERE start_ms<? AND n_markets>0 AND (start_ms<? OR event_id IN (SELECT event_id FROM results))", (now_ms - DAY_MS, now_ms - 7 * DAY_MS))]
    codes_ = [r["code"] for r in con.execute(
        "SELECT code FROM selections WHERE code NOT IN (SELECT code FROM my_codes) AND code NOT IN (SELECT code FROM bets) GROUP BY code HAVING MAX(start_ms)<? "
        "AND (MAX(start_ms)<? OR SUM(event_id NOT IN (SELECT event_id FROM results))=0)", (now_ms - DAY_MS, now_ms - 7 * DAY_MS))]
    return games, codes_


def old_counts(con):
    g, c = _old(con, int(time.time() * 1000))
    return len(g), len(c)


def tidy(con, vacuum=False):
    """Take away what is over: the markets, odds and price history of finished games, and finished codes he did not make or keep. Scores, the record of every pick
    shown, and how the fetched codes ended all stay. Returns (games, codes)."""
    from .analysis import codes as review, settle
    now = int(time.time() * 1000)
    games, old = _old(con, now)
    res, manual, per = results(con), manual_results(con), result_periods(con)
    pop = {c["code"]: c.get("popularity") for c in codes(con)}
    legs = load_all_legs(con) if old else {}
    for c in old:
        got = settle.settle_code(legs.get(c) or [], res, manual, c, per)
        if legs.get(c) and got["status"] in ("won", "lost"):
            s = review.summarise(legs[c])
            save_hub_outcome(con, c, pop.get(c), s["joint_prob"], s["exp_return"], got["status"], got["multiplier"], len(legs[c]))
        con.execute("DELETE FROM selections WHERE code=?", (c,))
        con.execute("DELETE FROM codes WHERE code=?", (c,))
    for i in games:
        r = con.execute("SELECT home, away, start_ms, sport_id FROM events WHERE event_id=?", (i,)).fetchone()
        small = {"eventId": i, "homeTeamName": r["home"], "awayTeamName": r["away"], "estimateStartTime": r["start_ms"], "sport": {"id": r["sport_id"] or "sr:sport:1"}, "markets": []}
        con.execute("UPDATE events SET body=?, n_markets=0 WHERE event_id=?", (pack(json.dumps(small)), i))
    for t in ("picks", "priced_at", "market_kinds", "type_bets", "outside_odds", "history"):
        con.executemany(f"DELETE FROM {t} WHERE event_id=?", [(i,) for i in games])
    old_s = int(time.time()) - 2 * 86400
    con.execute("DELETE FROM blobs WHERE key LIKE 'live:%' AND saved_at<?", (old_s,))
    for t, col in (("activity", "ts"), ("llm_cache", "saved_at")):
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone():
            con.execute(f"DELETE FROM {t} WHERE {col}<?", (old_s,))
    con.commit()
    if vacuum:
        try:
            con.execute("VACUUM")
        except Exception:
            pass
    return len(games), len(old)


def delete_all_codes(con):
    n = con.execute("SELECT COUNT(*) FROM codes").fetchone()[0]
    for q in ("selections", "codes", "my_codes", "made_codes"):
        con.execute(f"DELETE FROM {q}")
    con.execute("DELETE FROM blobs WHERE key LIKE 'made_code:%' OR key LIKE 'slips_%'")
    con.commit()
    return n


# settings that only describe the moment, not a choice the person made
_PASSING = ("groq_pause_until", "groq_pause_research", "groq_retry_pending", "review_left", "or_pause_until", "last_cover")


def start_over(con, bets_too=False):
    """Empty every table: games, odds, codes, team stats, results, AI answers, the track record, the league list and
    the fetch queue. It goes by the tables that exist, so one added later is cleared too. Settings stay (keys, the
    bookmark's key, bankroll), and so do recorded bets with their codes and scores unless bets_too.
    Returns (codes, games) deleted."""
    con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        before = [con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("codes", "events")]
        keep = {}
        if not bets_too:
            of_bets = "code IN (SELECT code FROM bets)"
            scored = f"event_id IN (SELECT event_id FROM selections WHERE {of_bets})"
            keep = {"bets": "1", "codes": of_bets, "selections": of_bets, "leg_results": of_bets, "made_codes": of_bets,
                    "results": scored, "result_periods": scored}
        # today's count of OpenRouter requests stays: their daily limit does not start over with the app
        keep["blobs"] = "key = 'settings' OR key LIKE 'or_day:%'"
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        order = [t for t in ("results", "result_periods") if t in tables]        # they look at the codes, so they go first
        order += [t for t in tables if t not in order and t not in ("selections", "bets")] + ["selections", "bets"]
        for t in order:
            con.execute(f'DELETE FROM "{t}"' + (f" WHERE NOT ({keep[t]})" if t in keep else ""))
        s = settings(con)
        con.execute("UPDATE blobs SET body=? WHERE key='settings'", (json.dumps({k: v for k, v in s.items() if k not in _PASSING}),))
        con.commit()
    except Exception:
        con.rollback()
        raise
    try:
        con.execute("VACUUM")                    # gives the disk space back; skipped if someone is reading
    except Exception:
        pass
    return before[0] - (con.execute("SELECT COUNT(*) FROM codes").fetchone()[0]), before[1]


def counts(con):
    q = lambda sql: con.execute(sql).fetchone()[0]
    return {"codes": q("SELECT COUNT(*) FROM codes"), "games": q("SELECT COUNT(*) FROM events"),
            "old_games": q(f"SELECT COUNT(*) FROM events WHERE start_ms < {int(time.time() * 1000) - 86400000}")}


# ---------- results, bets, settings ----------
def save_result(con, event_id, h1, a1, h2, a2, periods=None):
    con.execute("INSERT OR REPLACE INTO results VALUES(?,?,?,?,?,?)", (event_id, h1, a1, h2, a2, int(time.time())))
    if periods:
        con.execute(
            "INSERT OR REPLACE INTO result_periods(event_id, period_json, reg_h, reg_a, went_ot) VALUES(?,?,?,?,?)",
            (event_id, json.dumps(periods), periods.get("reg_h"), periods.get("reg_a"), int(periods.get("went_ot") or 0)),
        )
    con.commit()


def results(con):
    return {r["event_id"]: (r["h1"], r["a1"], r["h2"], r["a2"]) for r in con.execute("SELECT * FROM results")}


def result_periods(con):
    out = {}
    try:
        for r in con.execute("SELECT * FROM result_periods"):
            data = json.loads(r["period_json"]) if r["period_json"] else {}
            data["reg"] = (r["reg_h"], r["reg_a"]) if (r["reg_h"] is not None and r["reg_a"] is not None) else None
            data["went_ot"] = bool(r["went_ot"])
            out[r["event_id"]] = data
        order = {}                                            # who scored when, from the goal log of the season files (goal_log.py)
        for r in con.execute("""SELECT g.match_id, g.team_id, g.player, g.minute, g.rowid AS n FROM season_goals g
                                WHERE 'sr:match:' || g.match_id IN (SELECT event_id FROM results) ORDER BY g.rowid"""):
            order.setdefault(r["match_id"], []).append(r)
        for mid, rows in order.items():
            teams = [r["team_id"] for r in rows if not r["player"]]           # the home team was written down first
            if len(teams) == 2 and teams[0] != teams[1]:
                out.setdefault(f"sr:match:{mid}", {})["goals"] = [("h" if r["team_id"] == teams[0] else "a", r["minute"]) for r in rows if r["player"]]
    except Exception:
        pass
    return out


def set_leg_result(con, code, sel_key, status):
    """Manual result for one leg ('won', 'lost', 'void'), or clear it with status None."""
    if status in ("won", "lost", "void"):
        con.execute("INSERT OR REPLACE INTO leg_results VALUES(?,?,?)", (code, sel_key, status))
    else:
        con.execute("DELETE FROM leg_results WHERE code=? AND sel_key=?", (code, sel_key))
    con.commit()


def manual_results(con):
    return {(r["code"], r["sel_key"]): r["status"] for r in con.execute("SELECT * FROM leg_results")}


def add_bet(con, code, stake, placed_at=None, payout=None):
    con.execute("INSERT INTO bets(code, stake, placed_at, payout) VALUES(?,?,?,?)",
                (code, stake, placed_at or int(time.time()), payout))
    con.commit()


def set_payout(con, bet_id, payout):
    """What SportyBet actually paid (for cash-outs or when a leg was settled differently). None = work it out."""
    con.execute("UPDATE bets SET payout=? WHERE id=?", (payout, bet_id))
    con.commit()


def delete_bet(con, bet_id):
    con.execute("DELETE FROM bets WHERE id=?", (bet_id,))
    con.commit()


def bets(con):
    return [dict(r) for r in con.execute("SELECT * FROM bets ORDER BY placed_at DESC, id DESC")]


def settings(con):
    r = get_blob(con, "settings")
    return r[0] if r else {}


def save_settings(con, **values):
    s = settings(con)
    s.update(values)
    put_blob(con, "settings", "meta", s)


# ---------- price history ----------
def record_history(con, ev, ts=None, priced=None):
    """Keep each price the first time it's seen and whenever it changes, so odds movement can be followed
    without storing every unchanged price at every import. priced: {family: build_priced(ev, family)}, if done."""
    ts = ts or int(time.time())
    priced = priced or _priced_by_family(ev)
    last = {r["label"]: r["odds"] for r in con.execute(
        """SELECT h.label, h.odds FROM history h
           JOIN (SELECT label, MAX(ts) AS ts FROM history WHERE event_id=? GROUP BY label) m
             ON h.label=m.label AND h.ts=m.ts WHERE h.event_id=?""", (ev["eventId"], ev["eventId"]))}
    rows = [(ev["eventId"], fam, label, v["odds"], v["prob"], ts)
            for fam, f_priced in priced.items() for label, v in f_priced.items()
            if last.get(label) != v["odds"]]
    con.executemany("INSERT INTO history VALUES(?,?,?,?,?,?)", rows)
    return len(rows)


def price_history(con, event_id, label):
    return [dict(r) for r in con.execute(
        "SELECT ts, odds, prob FROM history WHERE event_id=? AND label=? ORDER BY ts", (event_id, label))]


def prune_history(con):
    """Remove rows that repeat the previous price for the same pick (left by older versions of the app)."""
    before = con.execute("SELECT COUNT(*) FROM history").fetchone()[0]
    con.execute("""DELETE FROM history WHERE rowid IN (
        SELECT rowid FROM (SELECT rowid, odds, LAG(odds) OVER (PARTITION BY event_id, label ORDER BY ts) AS prev
                           FROM history) WHERE prev = odds)""")
    con.commit()
    return before - con.execute("SELECT COUNT(*) FROM history").fetchone()[0]


def first_prices(con, event_id):
    """{label: odds at the first import} for one game."""
    q = """SELECT h.label, h.odds FROM history h
           WHERE h.event_id=? AND h.ts=(SELECT MIN(ts) FROM history WHERE event_id=h.event_id AND label=h.label)"""
    return {r["label"]: r["odds"] for r in con.execute(q, (event_id,))}


# ---------- booking codes ----------
def save_code(con, code, sels, source=None, popularity=None, commit=True):
    """Save a code's legs, replacing an older copy. source: 'hub' for a code from SportyBet's Code Hub; a later fetch
    of the same code by hand keeps that label and its popularity."""
    con.execute("""INSERT INTO codes(code, fetched_at, n_selections, source, popularity) VALUES(?,?,?,?,?)
                   ON CONFLICT(code) DO UPDATE SET fetched_at=excluded.fetched_at, n_selections=excluded.n_selections,
                   source=COALESCE(excluded.source, codes.source),
                   popularity=COALESCE(excluded.popularity, codes.popularity)""",
                (code, int(time.time()), len(sels), source, popularity))
    con.execute("DELETE FROM selections WHERE code=?", (code,))
    con.executemany(
        """INSERT OR IGNORE INTO selections(code, sel_key, event_id, match, league, market, pick, odds, start_ms,
               market_id, specifier, outcome_id, prob, pick_type) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [(code, s["sel_key"], s["event_id"], s["match"], s["league"], s["market"],
          s["pick"], s["odds"], s["start_ms"], s.get("market_id"), s.get("specifier"), s.get("outcome_id"),
          s.get("prob"), s.get("pick_type")) for s in sels])
    if commit:
        con.commit()


def delete_code(con, code):
    con.execute("DELETE FROM selections WHERE code=?", (code,))
    con.execute("DELETE FROM codes WHERE code=?", (code,))
    con.commit()


def codes(con):
    return [dict(r) for r in con.execute(
        "SELECT code, fetched_at, n_selections, source, popularity FROM codes ORDER BY fetched_at DESC")]


def mark_made(con, code):
    """A code CodeMatch made: its picks were vetted before it was made, so the Audit and Code Surgeon skip it."""
    con.execute("CREATE TABLE IF NOT EXISTS made_codes(code TEXT PRIMARY KEY, made_at INTEGER)")
    con.execute("INSERT OR IGNORE INTO made_codes VALUES(?, ?)", (code, int(time.time())))
    con.commit()


def is_made(con, code):
    con.execute("CREATE TABLE IF NOT EXISTS made_codes(code TEXT PRIMARY KEY, made_at INTEGER)")
    return bool(con.execute("SELECT 1 FROM made_codes WHERE code=?", (code,)).fetchone())


def pulled_codes(con):
    """Codes pulled from SportyBet (pasted, fetched or from the Code Hub), not the ones CodeMatch made. These are
    the ones the Audit and the Code Surgeon check."""
    con.execute("CREATE TABLE IF NOT EXISTS made_codes(code TEXT PRIMARY KEY, made_at INTEGER)")
    return [dict(r) for r in con.execute(
        """SELECT code, fetched_at, n_selections, source, popularity FROM codes
           WHERE code NOT IN (SELECT code FROM made_codes) ORDER BY fetched_at DESC""")]


# Names for the leagues Code Hub codes use most, so they read well before the league list is fetched. The league
# directory and imported games take precedence.
KNOWN_LEAGUES = {
    "sr:tournament:17": "England Premier League", "sr:tournament:18": "England Championship",
    "sr:tournament:24": "England League One", "sr:tournament:25": "England League Two",
    "sr:tournament:19": "England FA Cup", "sr:tournament:21": "England EFL Cup",
    "sr:tournament:8": "Spain LaLiga", "sr:tournament:54": "Spain LaLiga 2",
    "sr:tournament:23": "Italy Serie A", "sr:tournament:53": "Italy Serie B",
    "sr:tournament:35": "Germany Bundesliga", "sr:tournament:44": "Germany 2. Bundesliga",
    "sr:tournament:217": "Germany DFB Pokal", "sr:tournament:34": "France Ligue 1", "sr:tournament:182": "France Ligue 2",
    "sr:tournament:37": "Netherlands Eredivisie", "sr:tournament:238": "Portugal Liga Portugal",
    "sr:tournament:36": "Scotland Premiership", "sr:tournament:38": "Belgium Pro League",
    "sr:tournament:52": "Turkey Super Lig", "sr:tournament:203": "Russia Premier League",
    "sr:tournament:185": "Greece Super League", "sr:tournament:39": "Denmark Superliga",
    "sr:tournament:40": "Sweden Allsvenskan", "sr:tournament:20": "Norway Eliteserien",
    "sr:tournament:215": "Switzerland Super League", "sr:tournament:45": "Austria Bundesliga",
    "sr:tournament:242": "USA MLS", "sr:tournament:325": "Brazil Serie A",
    "sr:tournament:7": "UEFA Champions League", "sr:tournament:679": "UEFA Europa League",
    "sr:tournament:34480": "UEFA Conference League",
}

KNOWN_BASKETBALL_LEAGUES = {
    "sr:tournament:132": "USA NBA",
    "sr:tournament:648": "USA NCAA",
    "sr:tournament:486": "USA WNBA",
    "sr:tournament:28370": "USA NCAA Division I Championship",
    "sr:tournament:33946": "USA NCAA Division I Women Championship",
    "sr:tournament:138": "International Euroleague",
    "sr:tournament:141": "International Eurocup",
    "sr:tournament:14051": "International FIBA Champions League",
    "sr:tournament:1438": "International United League",
    "sr:tournament:36321": "International BNXT League",
    "sr:tournament:264": "Spain Liga ACB",
    "sr:tournament:262": "Italy Serie A",
    "sr:tournament:227": "Germany BBL",
    "sr:tournament:359": "Germany BBL Pokal",
    "sr:tournament:519": "Turkiye Super Lig",
    "sr:tournament:156": "France LNB Elite",
    "sr:tournament:304": "Greece Basketball League",
    "sr:tournament:975": "Lithuania LKL",
    "sr:tournament:1524": "Australia NBL",
}


def save_hub_outcome(con, code, popularity, prob, ret, status, multiplier, n_legs):
    """A finished Code Hub code's result, kept for the track record after the code itself is deleted."""
    con.execute("INSERT OR REPLACE INTO hub_outcomes VALUES(?,?,?,?,?,?,?,?)",
                (code, popularity, prob, ret, status, multiplier, n_legs, int(time.time())))


def hub_outcomes(con):
    return [dict(r) for r in con.execute("SELECT * FROM hub_outcomes")]


def purge_old_hub(con, before_ms):
    """Delete Code Hub codes whose last game kicked off before before_ms, unless a bet was recorded on them."""
    old = [r["code"] for r in con.execute(
        """SELECT c.code FROM codes c JOIN selections s ON s.code = c.code WHERE c.source = 'hub'
           AND c.code NOT IN (SELECT code FROM bets) GROUP BY c.code HAVING MAX(s.start_ms) < ?""", (before_ms,))]
    for c in old:
        con.execute("DELETE FROM selections WHERE code=?", (c,))
        con.execute("DELETE FROM leg_results WHERE code=?", (c,))
        con.execute("DELETE FROM codes WHERE code=?", (c,))
    if old:
        con.commit()
    return len(old)


def leagues_in_use(con, sport_id, now_ms, back_days=2):
    """[(tournament id, name)] of the leagues of one sport that have games from {back_days} days ago onwards in the
    saved games: the ones worth refreshing together with the league the person asked for."""
    cond = "(sport_id = ? OR sport_id IS NULL)" if sport_id == "sr:sport:1" else "sport_id = ?"
    rows = con.execute(f"SELECT DISTINCT tournament_id FROM events WHERE tournament_id IS NOT NULL AND {cond} "
                       "AND start_ms >= ? ORDER BY tournament_id", (sport_id, now_ms - back_days * 86400000)).fetchall()
    names = league_names(con)
    return [(r["tournament_id"], names.get(r["tournament_id"], r["tournament_id"])) for r in rows]


def leagues_playing(con, sport_id, now_ms, days=2, back_days=1):
    """[(tournament id, name)] of the leagues of one sport with a saved game from {back_days} day ago to {days} days
    ahead. These are the leagues worth fetching again when only the next few days matter."""
    cond = "(sport_id = ? OR sport_id IS NULL)" if sport_id == "sr:sport:1" else "sport_id = ?"
    rows = con.execute(f"SELECT DISTINCT tournament_id FROM events WHERE tournament_id IS NOT NULL AND {cond} "
                       "AND start_ms >= ? AND start_ms < ? ORDER BY tournament_id",
                       (sport_id, now_ms - back_days * 86400000, now_ms + days * 86400000)).fetchall()
    names = league_names(con)
    return [(r["tournament_id"], names.get(r["tournament_id"], r["tournament_id"])) for r in rows]


def leagues_to_check(con, sport_id, now_ms, days=2):
    """[(tournament id, name)] of saved leagues whose saved games can no longer say if they play in the next few days:
    their games were saved over 12 hours ago, and there is no later game saved in the last 3 days to show the next
    round is further off. Longest since last asked for comes first, then the ones that played most recently."""
    cond = "(sport_id = ? OR sport_id IS NULL)" if sport_id == "sr:sport:1" else "sport_id = ?"
    end, now_s = now_ms + days * 86400000, now_ms // 1000
    rows = con.execute(f"SELECT tournament_id AS tid, MAX(start_ms) AS last, MAX(saved_at) AS saved, "
                       f"SUM(start_ms >= ? AND start_ms < ?) AS soon FROM events WHERE tournament_id IS NOT NULL AND {cond} "
                       "GROUP BY tournament_id", (now_ms, end, sport_id)).fetchall()
    out = []
    for r in rows:
        age = now_s - (r["saved"] or 0)
        if r["soon"] or age < 12 * 3600 or ((r["last"] or 0) >= end and age < 3 * 86400):
            continue
        b = get_blob(con, f"lg_asked:{r['tid']}")
        out.append((b[0].get("ts", 0) if b else 0, -(r["last"] or 0), r["tid"]))
    names = league_names(con)
    return [(tid, names.get(tid, tid)) for _, _, tid in sorted(out)]


def league_names(con):
    """tournament id -> 'Country League', from imported games and the league directory, for codes that arrive with
    only a tournament id (Code Hub)."""
    out = {**KNOWN_LEAGUES, **KNOWN_BASKETBALL_LEAGUES}
    for sid in ("sr:sport:1", "sr:sport:2"):
        d, _ = directory(con, sport_id=sid)
        if d:
            try:
                for c in d["data"]["sportList"][0]["categories"]:
                    for t in c.get("tournaments", []):
                        out[t["id"]] = f'{c.get("name", "")} {t.get("name", "")}'.strip()
            except (KeyError, IndexError, TypeError):
                pass
    tours, _, _ = outrights_directory(con, "sr:sport:2")
    for t in tours:
        out.setdefault(t["id"], f'{t.get("categoryName", "")} {t.get("name", "")}'.strip())
    for r in con.execute("SELECT DISTINCT tournament_id, tournament, category FROM events WHERE tournament_id IS NOT NULL"):
        out[r["tournament_id"]] = f'{r["category"] or ""} {r["tournament"] or ""}'.strip()
    return out


def load_legs(con, code):
    rows = []
    for r in con.execute(
        """SELECT s.*, e.sport_id AS event_sport_id
           FROM selections s LEFT JOIN events e ON e.event_id = s.event_id
           WHERE s.code=? ORDER BY s.start_ms, s.match""",
        (code,),
    ):
        d = dict(r)
        if d.get("event_sport_id"):
            d["sport_id"] = d["event_sport_id"]
        rows.append(d)
    return rows


def load_all_legs(con):
    """Load selections for all codes in a single query, grouped by code."""
    out = defaultdict(list)
    for r in con.execute(
        """SELECT s.*, e.sport_id AS event_sport_id
           FROM selections s LEFT JOIN events e ON e.event_id = s.event_id
           ORDER BY s.code, s.start_ms, s.match"""
    ):
        d = dict(r)
        if d.get("event_sport_id"):
            d["sport_id"] = d["event_sport_id"]
        out[d["code"]].append(d)
    return out


def top_selections(con, limit=25):
    return con.execute("""
        SELECT match, league, market, pick, COUNT(DISTINCT code) AS n, ROUND(AVG(odds),2) AS odds
        FROM selections GROUP BY sel_key HAVING n > 1 ORDER BY n DESC, match LIMIT ?""", (limit,)).fetchall()


def name_leagues(con):
    """Legs saved with only a tournament id (Code Hub, before the league was known) get its name once the league
    list or one of its games has been imported."""
    raw = [r["league"] for r in con.execute("SELECT DISTINCT league FROM selections WHERE league LIKE 'sr:tournament:%'")]
    if not raw:
        return 0
    names = league_names(con)
    n = 0
    for tid in raw:
        if names.get(tid):
            n += con.execute("UPDATE selections SET league=? WHERE league=?", (names[tid], tid)).rowcount
    con.commit()
    return n
