"""The calendar: every upcoming game SportyBet lists, by day and league. Of its odds only one number is kept: what SportyBet keeps of 100 on who wins,
which says how dear a league is before any game is fetched.

One press asks for all of them, 100 to a page. The page then shows the leagues playing on the days the person types. The
games of the leagues they tick are fetched in full. Kept in a table of its own, so a game that was only listed can never
become a pick: picks are made from the events table.
"""
import datetime
import math
import time

from . import store

PAGE = 100
MAX_PAGES = 30                      # 3,000 games: far more than SportyBet lists, and a stop if its total is ever wrong
LIST_FRESH = 3600                   # after this many seconds the list of leagues is fetched again before any can be ticked
NEAR_DAYS = 7                       # days with a button of their own; the rest share one
URL = "https://www.sportybet.com/api/gh/factsCenter/pcUpcomingEvents?sportId={sport}&marketId={market}&pageSize={size}&pageNum={page}"
MARKET = {"sr:sport:1": "1", "sr:sport:2": "219%2C1"}        # the smallest answer: one market a game
SPORT_NAME = {"sr:sport:1": "football", "sr:sport:2": "basketball"}


def request(sport_id, page):
    """What the CodeMatch button asks SportyBet for: one page of the calendar."""
    return {"label": f"{SPORT_NAME[sport_id]} calendar, page {page}",
            "url": URL.format(sport=sport_id.replace(":", "%3A"), market=MARKET[sport_id], size=PAGE, page=page)}


def is_calendar(obj):
    d = obj.get("data") if isinstance(obj, dict) else None
    return isinstance(d, dict) and "totalNum" in d and isinstance(d.get("tournaments"), list)


def _simulated(category, league):
    """Games a computer plays. Team stats say nothing about them, so they are never offered."""
    text = f"{category or ''} {league or ''}"
    return "Simulated" in text or text.split()[-1:] == ["SRL"]


GOOD, FAIR = 6.0, 8.0               # a league where SportyBet keeps at most this much of 100 on who wins has a good price, or a fair one
SOON_H, SOON_GAP = 3, 15 * 60 * 1000 # "Next 3 hours", without the games that start before the AI and the code are done


def cut(event):
    """What SportyBet keeps of every 100 on who wins this game, from the odds of every outcome, or None."""
    for m in event.get("markets") or []:
        if str(m.get("id")) not in ("1", "219"):
            continue
        try:
            odds = [float(o.get("odds") or 0) for o in m.get("outcomes") or [] if str(o.get("isActive", 1)) != "0"]
        except (TypeError, ValueError):
            continue
        if len(odds) == (2 if str(m["id"]) == "219" else 3) and min(odds) > 1:
            return round(100 * (1 - 1 / sum(1 / o for o in odds)), 2)
    return None


def price_word(value):
    return None if value is None else "good" if value <= GOOD else "fair" if value <= FAIR else "dear"


def prices(con, sport_id, now_ms):
    """{league: what SportyBet keeps of 100 there, over its listed games}."""
    return {r["tournament_id"]: r["cut"] for r in con.execute(
        "SELECT tournament_id, AVG(cut) AS cut FROM fixtures WHERE sport_id=? AND simulated=0 AND start_ms>? AND cut IS NOT NULL GROUP BY tournament_id", (sport_id, now_ms))}


def save_page(con, obj):
    """Save one page. Returns (sport id, games on it, SportyBet's own total)."""
    now, rows, sport = int(time.time()), [], None
    for t in obj["data"]["tournaments"]:
        for e in t.get("events") or []:
            sp = e.get("sport") or {}
            cat = sp.get("category") or {}
            sport = sp.get("id") or sport or "sr:sport:1"
            if not e.get("eventId") or not e.get("estimateStartTime"):
                continue
            category = t.get("categoryName") or cat.get("name")
            rows.append((e["eventId"], sport, t.get("id"), t.get("name"), category, e.get("homeTeamName") or "?", e.get("awayTeamName") or "?",
                         int(e["estimateStartTime"]), int(e.get("totalMarketSize") or 0), int(_simulated(category, t.get("name"))), now, cut(e)))
    if not rows:
        return sport, 0, int(obj["data"].get("totalNum") or 0)
    con.executemany("INSERT OR REPLACE INTO fixtures(event_id, sport_id, tournament_id, tournament, category, home, away, start_ms, "
                    "n_total, simulated, seen_at, cut) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    total = int(obj["data"].get("totalNum") or 0)
    meta = _meta(con, sport)
    store.put_blob(con, f"calendar:{sport}", "meta", {"total": total, "started": meta.get("started") or now})
    con.commit()
    return sport, len(rows), total


def _meta(con, sport_id):
    got = store.get_blob(con, f"calendar:{sport_id}")
    return got[0] if got and isinstance(got[0], dict) else {}


def begin(con, sport_id, total, started):
    """A new fetch of the calendar has its first page in: count from here."""
    store.put_blob(con, f"calendar:{sport_id}", "meta", {"total": total, "started": started})
    return range(2, min(math.ceil(total / PAGE), MAX_PAGES) + 1)


def finish(con, sport_id):
    """Once every game is in, forget the ones SportyBet no longer lists. An incomplete fetch deletes nothing."""
    m = _meta(con, sport_id)
    if m and progress(con, sport_id)["missing"] == 0:
        con.execute("DELETE FROM fixtures WHERE sport_id=? AND seen_at<?", (sport_id, m["started"]))
        _note_new(con, sport_id, m["started"])
    con.execute("DELETE FROM fixtures WHERE start_ms<?", (int(time.time() * 1000) - 86400000,))
    con.commit()


def _note_new(con, sport_id, started):
    """Keep which leagues this list has that no list before it had."""
    old = (store.get_blob(con, f"leagues_seen:{sport_id}") or [{}])[0]
    if old.get("started") == started:                    # this list was counted already
        return
    now = {r[0] for r in con.execute("SELECT DISTINCT tournament_id FROM fixtures WHERE sport_id=? AND simulated=0 AND tournament_id IS NOT NULL", (sport_id,))}
    known = set(old.get("known") or [])
    store.put_blob(con, f"leagues_seen:{sport_id}", "meta", {"started": started, "known": sorted(known | now), "new": sorted(now - known) if known else []})


def new_leagues(con, sport_id):
    return set((store.get_blob(con, f"leagues_seen:{sport_id}") or [{}])[0].get("new") or [])


def progress(con, sport_id):
    """{total, got, missing, at}: SportyBet's own total against what was saved, so a short fetch is never hidden."""
    m = _meta(con, sport_id)
    if not m:
        return {"total": 0, "got": 0, "missing": 0, "at": None}
    r = con.execute("SELECT COUNT(*) AS n, MAX(seen_at) AS at FROM fixtures WHERE sport_id=? AND seen_at>=?", (sport_id, m["started"])).fetchone()
    return {"total": m["total"], "got": r["n"], "missing": max(0, m["total"] - r["n"]), "at": r["at"]}


def find(con, event_ids):
    """[{event_id, home, away, tournament, category, start_ms, sport_id}] for these games, from the calendar or the saved games."""
    out = {}
    for table in ("events", "fixtures"):                 # the calendar last: it knows a moved kick-off first
        for i in range(0, len(event_ids), 400):
            part = event_ids[i:i + 400]
            for r in con.execute(f"SELECT event_id, home, away, tournament, category, start_ms, sport_id FROM {table} "
                                 f"WHERE event_id IN ({','.join('?' * len(part))})", part):
                out[r["event_id"]] = dict(r)
    return sorted(out.values(), key=lambda r: r["start_ms"] or 0)


def in_leagues(con, sport_id, tids, start_ms, end_ms):
    """The games of these leagues that kick off in this time and have not started, soonest first. Simulated ones never."""
    now, blocked, out = int(time.time() * 1000), store.banned_ids(con), {}
    if not tids:
        return []
    marks = ",".join("?" * len(tids))
    for table, extra in (("events", ""), ("fixtures", " AND simulated=0")):          # the calendar last: it knows a moved kick-off first
        for r in con.execute(f"SELECT event_id, tournament_id, home, away, tournament, category, start_ms, sport_id FROM {table} "
                             f"WHERE tournament_id IN ({marks}) AND COALESCE(sport_id, 'sr:sport:1')=? AND start_ms>=? AND start_ms<? AND start_ms>?{extra}",
                             [*tids, sport_id, start_ms, end_ms, now]):
            if r["event_id"] not in blocked and str(r["event_id"]).split(":")[-1].isdigit():
                out[r["event_id"]] = dict(r)
    return sorted(out.values(), key=lambda r: (r["start_ms"], r["home"]))


def listed_total(con, event_id):
    """How many markets the calendar said this game has, or 0."""
    r = con.execute("SELECT n_total FROM fixtures WHERE event_id=?", (event_id,)).fetchone()
    return (r["n_total"] or 0) if r else 0


def _day_name(day, today):
    if day == today:
        return "Today"
    if day == today + datetime.timedelta(days=1):
        return "Tomorrow"
    return f"{day:%a} {day.day} {day:%b}"


def _chips(days):
    """One row per league over all days, for the ticks: {tid, name, category, days: {2026-12-27: [games, ready]}, top}, the best priced first."""
    from datetime import timezone
    out = {}
    for d in days:
        for lg in d["leagues"]:
            if not lg["tid"]:
                continue
            c = out.setdefault(lg["tid"], {"tid": lg["tid"], "name": lg["name"], "category": lg["category"], "days": {}, "top": 0, "cuts": []})
            for g in lg["games"]:
                n = c["days"].setdefault(datetime.datetime.fromtimestamp(g["start_ms"] / 1000, timezone.utc).date().isoformat(), [0, 0])
                n[0] += 1
                n[1] += g["state"] == "in"
                c["top"] = max(c["top"], g["n_total"])
                c["cuts"] += [g["cut"]] if g.get("cut") is not None else []
    for c in out.values():
        cuts = c.pop("cuts")
        c["cut"] = sum(cuts) / len(cuts) if cuts else None
        c["price"] = price_word(c["cut"]) or "unknown"
    return sorted(out.values(), key=lambda c: (c["cut"] is None, round(c["cut"] or 0, 1), -c["top"], c["category"], c["name"]))


def board(con, sport_id, now_ms, stats_of=None):
    """What the page shows: {n, leagues, saved, hidden, days: [{key, name, n, leagues: [{name, category, n, games}]}], ...}.
    Games already kicked off are left out. Games saved some other way are listed too. stats_of(game) -> (state, words)."""
    from datetime import timezone
    blocked = store.banned_ids(con)
    saved = {r["event_id"]: dict(r) for r in con.execute(
        "SELECT event_id, tournament_id, tournament, category, home, away, start_ms, n_markets, saved_at, full_at, sport_id FROM events "
        "WHERE start_ms>? AND COALESCE(sport_id, 'sr:sport:1')=?", (now_ms, sport_id))}
    rows = {e: {**r, "n_total": 0} for e, r in saved.items()}
    hidden = 0
    for r in con.execute("SELECT * FROM fixtures WHERE sport_id=? AND start_ms>?", (sport_id, now_ms)):
        if r["simulated"]:
            rows.pop(r["event_id"], None)
            hidden += 1
        else:
            rows[r["event_id"]] = dict(r)
    today, days, n_ready = datetime.datetime.fromtimestamp(now_ms / 1000, timezone.utc).date(), {}, 0
    for r in rows.values():
        if r["event_id"] in blocked or not str(r["event_id"]).startswith("sr:match:"):
            continue
        ev = saved.get(r["event_id"])
        full = bool(ev and ev["full_at"])
        n_ready += full
        state, words = "listed", ""
        if ev and full:
            state, words = "in", "markets in"
            if stats_of:
                st, st_words = stats_of(ev)
                words += ", stats in" if st == "found" else ", no stats yet" if st == "not asked" else ", the stats did not come" if st == "asked" else f", {st_words}"
        elif ev:
            state, words = "short", "short list of markets only"
            if stats_of:
                words += f", {stats_of(ev)[1]}"
        day = datetime.datetime.fromtimestamp(r["start_ms"] / 1000, timezone.utc).date()
        near = (day - today).days < NEAR_DAYS
        key = day.isoformat() if near else "later"
        d = days.setdefault(key, {"key": key, "name": _day_name(day, today) if near else "Later", "near": near, "n": 0, "by": {}})
        d["n"] += 1
        lg = d["by"].setdefault(r["tournament_id"] or r["tournament"], {"tid": r["tournament_id"], "name": r["tournament"] or "Other", "category": r["category"] or "", "games": []})
        lg["games"].append({"eid": r["event_id"], "name": f'{r["home"]} v {r["away"]}', "start_ms": r["start_ms"], "n_total": r["n_total"],
                            "state": state, "words": words, "cut": r.get("cut")})
    out, leagues = [], set()
    for key in sorted(days):                              # dates sort before "later"
        d = days[key]
        for lid, lg in d["by"].items():
            lg["games"].sort(key=lambda g: (g["start_ms"], g["name"]))
            lg["n"] = len(lg["games"])
            leagues.add(lid)
        # the leagues SportyBet offers most on come first, which puts the big ones on top
        d["leagues"] = sorted(d.pop("by").values(), key=lambda lg: (-max(g["n_total"] for g in lg["games"]), lg["category"], lg["name"]))
        out.append(d)
    cal, new = progress(con, sport_id), new_leagues(con, sport_id)
    chips = [{**c, "new": c["tid"] in new} for c in _chips(out)]
    return {"n": sum(d["n"] for d in out), "chips": chips, "fresh": bool(cal["at"] and now_ms / 1000 - cal["at"] <= LIST_FRESH), "leagues": len(leagues), "ready": n_ready, "saved": len(saved), "hidden": hidden, "days": out,
            **{f"cal_{k}": v for k, v in cal.items()}}
