"""What other bookmakers pay for the same bet (The Odds API, free: 500 credits a month).

Pinnacle takes the smallest cut and accepts winners, so its price without that cut is the best public estimate of a chance. On 48,018 past
games (29 Dec 2026), bets that paid over 5% less than it gave back 90 per 100, bets that paid about the same gave back 100. So where there
is an outside price it replaces SportyBet's own chance. It is no promise of a profit: above fair the differences were too small to prove one.

fetch(): one request for each league with a coming game: who wins, total and handicap, three credits. Kept 6 hours, and only so many a day.
apply(): puts the outside chance and cost on the bets it knows, and says by how much SportyBet pays more or less.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .. import store
from . import activity, names

BASE = "https://api.the-odds-api.com/v4/sports"
SHARP = "pinnacle"
MARKETS = "h2h,totals,spreads"
COST = 3                        # credits a league: three markets, one region
FRESH = 6 * 3600                # a league is not asked for again within this time
OLD = 12 * 3600                 # an outside price older than this says nothing any more
DAY_CAP = 18                    # credits a day, more when the month has them to spare
KEEP_BACK = 10
TIMEOUT = 10
NEED_BOOKS = 4                  # without Pinnacle, the average of at least this many bookmakers
SAME = -2.0                     # paying up to this much less than the outside price still counts as about the same
WRONG_GAME = 0.15               # chances further apart than this mean the two prices are not about the same game
LEAGUES = {                     # SportyBet's league number: the name The Odds API uses
    "17": "soccer_epl", "18": "soccer_efl_champ", "24": "soccer_england_league1", "25": "soccer_england_league2", "8": "soccer_spain_la_liga", "54": "soccer_spain_segunda_division",
    "35": "soccer_germany_bundesliga", "44": "soccer_germany_bundesliga2", "23": "soccer_italy_serie_a", "53": "soccer_italy_serie_b", "34": "soccer_france_ligue_one",
    "182": "soccer_france_ligue_two", "7": "soccer_uefa_champs_league", "679": "soccer_uefa_europa_league", "17015": "soccer_uefa_europa_conference_league",
    "37": "soccer_netherlands_eredivisie", "238": "soccer_portugal_primeira_liga", "52": "soccer_turkey_super_league", "38": "soccer_belgium_first_div", "36": "soccer_spl",
    "325": "soccer_brazil_campeonato", "242": "soccer_usa_mls", "19": "soccer_fa_cup", "329": "soccer_spain_copa_del_rey", "185": "soccer_greece_super_league",
    "39": "soccer_denmark_superliga", "40": "soccer_sweden_allsvenskan", "20": "soccer_norway_eliteserien", "202": "soccer_poland_ekstraklasa",
    "215": "soccer_switzerland_superleague", "45": "soccer_austria_bundesliga", "132": "basketball_nba", "138": "basketball_euroleague"}


class OutsideError(Exception):
    pass


def config(con):
    s = store.settings(con) or {}
    return {"key": (os.environ.get("ODDS_API_KEY") or s.get("odds_key") or "").strip(), "from_env": bool(os.environ.get("ODDS_API_KEY")), "left": s.get("odds_left")}


def active(con):
    return bool(config(con)["key"])


def _get(con, path, **q):
    """One request. The key goes only to The Odds API and never into a message or a log."""
    url = f"{BASE}{path}?" + urllib.parse.urlencode({"apiKey": config(con)["key"], **q})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "CodeMatch/1.0"}), timeout=TIMEOUT) as r:
            left, body = r.headers.get("x-requests-remaining"), json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise OutsideError({401: "the key was refused, or this month's free credits are used up", 422: "it does not know this league", 429: "it was asked too often"}
                           .get(e.code, f"it answered with error {e.code}")) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise OutsideError("it could not be reached") from None
    except ValueError:
        raise OutsideError("its answer could not be read") from None
    if left is not None:
        try:
            store.save_settings(con, odds_left=int(float(left)))
        except ValueError:
            pass
    return body


def test_connection(con):
    if not active(con):
        return False, "No key saved yet."
    try:
        n = len(_get(con, "/"))                                # the list of leagues costs nothing
    except OutsideError as e:
        return False, f"The Odds API: {e}."
    left = config(con)["left"]
    return True, f"The Odds API works: {n} leagues in season" + (f", {left} credits left this month." if left is not None else ".")


def fair(odds):
    """The chances behind the odds of all outcomes of one market, with the bookmaker's cut taken out. Long shots carry more of the cut."""
    q = [1 / o for o in odds]
    if min(odds) <= 1 or not 0.98 <= sum(q) <= 1.25:
        return None
    lo, hi = 0.5, 3.0
    for _ in range(50):
        k = (lo + hi) / 2
        lo, hi = (k, hi) if sum(x ** k for x in q) > 1 else (lo, k)
    return [x ** k for x in q]


def _books(event):
    """{(market, line): {bookmaker: {side: odds}}}. A handicap line is the one of the home team."""
    out = {}
    side = {event.get("home_team"): "home", event.get("away_team"): "away", "Draw": "draw", "Over": "over", "Under": "under"}
    for b in event.get("bookmakers") or []:
        for m in b.get("markets") or []:
            for o in m.get("outcomes") or []:
                s, line = side.get(o.get("name")), o.get("point")
                if not s or m.get("key") not in ("h2h", "totals", "spreads") or not isinstance(o.get("price"), (int, float)):
                    continue
                if m["key"] == "h2h":
                    line = 0.0
                elif not isinstance(line, (int, float)):
                    continue
                elif m["key"] == "spreads" and s == "away":
                    line = -line
                out.setdefault((m["key"], float(line)), {}).setdefault(b.get("key"), {})[s] = float(o["price"])
    return out


def read(event, basketball):
    """[(market, line, side, chance, odds, source)] of one game: Pinnacle's chances, or the average of enough others."""
    rows = []
    for (market, line), books in _books(event).items():
        sides = ("home", "away") if market == "spreads" or market == "h2h" and basketball else ("home", "draw", "away") if market == "h2h" else ("over", "under")
        got = {}
        for b, prices in books.items():
            p = fair([prices[s] for s in sides]) if all(s in prices for s in sides) else None
            if p:
                got[b] = p
        if SHARP in got:
            p, source = got[SHARP], "Pinnacle"
        elif len(got) >= NEED_BOOKS:
            p = [sum(x[i] for x in got.values()) / len(got) for i in range(len(sides))]
            source = f"the average of {len(got)} bookmakers"
        else:
            continue
        for i, s in enumerate(sides):
            price = books[SHARP][s] if SHARP in got else sum(b[s] for k, b in books.items() if k in got) / len(got)
            rows.append((market, line, s, p[i], price, source))
    return rows


def _allowance(con):
    """How many credits may still be used today."""
    left = config(con)["left"]
    day = datetime.now(timezone.utc)
    spent = (store.get_blob(con, f"odds_day:{day:%Y-%m-%d}") or [{}])[0].get("n", 0)
    if left is None:
        return max(0, DAY_CAP - spent)
    days = max(1, (day.replace(day=28) - day).days + 3)
    return max(0, min(left - KEEP_BACK, max(DAY_CAP, (left - KEEP_BACK) // days) - spent))


def _spend(con):
    k = f"odds_day:{datetime.now(timezone.utc):%Y-%m-%d}"
    store.put_blob(con, k, "meta", {"n": (store.get_blob(con, k) or [{}])[0].get("n", 0) + COST})


def _season(con):
    """The leagues with odds right now. Asked once a day, free."""
    got = store.get_blob(con, "odds_leagues")
    if not got or time.time() - got[0].get("ts", 0) > 86400:
        keys = [s.get("key") for s in _get(con, "/") if isinstance(s, dict)]
        store.put_blob(con, "odds_leagues", "meta", {"keys": keys, "ts": int(time.time())})
        return set(keys)
    return set(got[0]["keys"])


def fetch(con, sport, start_ms, end_ms):
    """Get the outside prices of the fetched games on these days. Returns what to tell the person, or None when there is nothing to do."""
    if not active(con):
        return None
    sid, now = "sr:sport:2" if sport == "bb" else "sr:sport:1", int(time.time())
    games = {}
    for r in con.execute("SELECT event_id, tournament_id, tournament, home, away, start_ms FROM events WHERE COALESCE(sport_id, 'sr:sport:1')=? AND start_ms>? AND start_ms<? "
                         "AND full_at IS NOT NULL ORDER BY start_ms", (sid, max(start_ms, now * 1000), end_ms)):
        games.setdefault(str(r["tournament_id"] or "").split(":")[-1], []).append(dict(r))
    known = [(t, LEAGUES[t]) for t in sorted(games, key=lambda t: -len(games[t])) if t in LEAGUES]
    fresh = lambda key: now - (store.get_blob(con, f"odds_at:{key}") or [{}])[0].get("ts", 0) < FRESH
    todo = [(t, k) for t, k in known if not fresh(k)]
    if not known:
        return "No outside price: The Odds API does not cover these leagues."
    if not todo:
        return None
    aid = activity.start(con, "outside", f"Checking other bookmakers for {len(todo)} league{'s' if len(todo) != 1 else ''}", "The Odds API")
    matched, skipped, trouble = 0, 0, None
    try:
        season = _season(con)
        for t, k in todo:
            if k not in season:
                continue
            if _allowance(con) < COST:
                skipped += 1
                continue
            body = _get(con, f"/{k}/odds/", regions="eu", markets=MARKETS, oddsFormat="decimal")
            _spend(con)
            store.put_blob(con, f"odds_at:{k}", "meta", {"ts": now})
            matched += _save(con, games[t], body if isinstance(body, list) else [], sport == "bb", now)
            con.commit()
    except OutsideError as e:
        trouble = f"The Odds API: {e}."
    con.commit()
    left = config(con)["left"]
    said = f"{matched} game{'s' if matched != 1 else ''} compared with other bookmakers" + (f". {skipped} league{'s' if skipped != 1 else ''} wait: today's share of the free credits is used" if skipped else "") \
        + (f". {left} credits left this month" if left is not None else "") + (f". {trouble}" if trouble else ".")
    activity.finish(con, aid, "error" if trouble and not matched else "done", said)
    return said


def _save(con, games, events, basketball, now):
    """Match the answer to our games by kick-off and both names, and keep the prices. Returns how many games were found."""
    at = {}
    for e in events:
        try:
            ts = datetime.fromisoformat(str(e.get("commence_time")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        at.setdefault(id(e), (ts, e))
    pairs, claimed = [], {}
    for g in games:
        near = [e for ts, e in at.values() if abs(ts - g["start_ms"] / 1000) <= 90 * 60]
        i = names.same_game(g["home"], g["away"], [(e.get("home_team"), e.get("away_team")) for e in near])
        if i is not None:
            pairs.append((g, near[i]))
            claimed[id(near[i])] = claimed.get(id(near[i]), 0) + 1
    n = 0
    for g, e in pairs:
        rows = read(e, basketball) if claimed[id(e)] == 1 else []      # two of our games that claim one price: neither gets it
        if not rows:
            continue
        n += 1
        con.execute("DELETE FROM outside_odds WHERE event_id=?", (g["event_id"],))
        con.executemany("INSERT OR REPLACE INTO outside_odds VALUES(?,?,?,?,?,?,?,?)", [(g["event_id"], *r, now) for r in rows])
        _log_gaps(con, g, basketball, now)
    return n


# ---------- the same bet on SportyBet ----------
_WINNER = {"fb": "1", "bb": "219"}


def _load(con, ids):
    out, now = {}, time.time()
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        for r in con.execute(f"SELECT * FROM outside_odds WHERE event_id IN ({','.join('?' * len(part))})", part):
            if now - r["at"] <= OLD:
                out.setdefault(r["event_id"], {})[(r["market"], r["line"], r["side"])] = (r["chance"], r["source"], r["at"])
    return out


def _line(spec, name):
    for part in str(spec or "").split("|"):
        if part.startswith(name + "="):
            try:
                return float(part.split("=", 1)[1])
            except ValueError:
                return None                              # 0:1 and the like: a handicap with a draw option
    return None


def chance(prices, c, basketball):
    """(chance that this bet wins when the stake does not come back, source) from the outside prices, or None when they do not cover it."""
    mid, pick, get = str(c.get("mid")), str(c.get("odesc") or c.get("desc") or "").strip(), lambda m, line, s: prices.get((m, line, s))
    low = pick.lower()
    side = "home" if low.startswith("home") else "away" if low.startswith("away") else "draw" if low == "draw" else "over" if low.startswith("over") else "under" if low.startswith("under") else None
    win = {s: get("h2h", 0.0, s) for s in ("home", "draw", "away")}
    if basketball:
        if mid == "219" and side in ("home", "away") and win[side]:
            return win[side][:2]
        line = _line(c.get("spec"), "total" if mid == "225" else "hcp")
        if mid not in ("225", "223") or line is None or not side:
            return None
        got = get("totals" if mid == "225" else "spreads", line, side)
        return got[:2] if got else None
    if mid == "1" and side and win.get(side):
        return win[side][:2]
    if mid == "10" and all(win.values()):
        out = {"home or draw": "away", "draw or away": "home", "home or away": "draw"}.get(low)
        return (1 - win[out][0], win[out][1]) if out else None
    if mid == "18" and side in ("over", "under"):
        line = _line(c.get("spec"), "total")
        got = get("totals", line, side) if line is not None and line * 2 == int(line * 2) else None
        return got[:2] if got else None
    if side not in ("home", "away") or mid not in ("11", "16"):
        return None
    line = 0.0 if mid == "11" else _line(c.get("spec"), "hcp")
    if line is None or line * 2 != int(line * 2):
        return None                                      # quarter lines pay back in halves
    got = get("spreads", line, side)
    if got:
        return got[:2]
    if not all(win.values()):
        return None
    h, d, a, source = win["home"][0], win["draw"][0], win["away"][0], win["home"][1]
    if line == 0:
        return ((h if side == "home" else a) / (h + a), source)
    if line == -0.5:
        return (h if side == "home" else a + d, source)
    if line == 0.5:
        return (h + d if side == "home" else a, source)
    return None


def _compare(prices, c, basketball):
    """(chance of winning outright, what 100 staked gives back on average, source) by the outside price, or None."""
    got = chance(prices, c, basketball)
    if not got:
        return None
    push = c.get("push") or c.get("push_prob") or 0.0
    own = c["prob"] / (1 - push) if push < 1 else 0
    if abs(got[0] - own) > WRONG_GAME:
        return None
    return got[0] * (1 - push), 100 * (push + (1 - push) * got[0] * c["odds"]), got[1]


def apply(con, rows, basketball):
    """Put the outside chance and cost on every bet it covers, in ranking.games' rows. c['outside'] = {gap, source}: gap is what SportyBet pays
    more (or less, below zero) than the outside price, in percent."""
    known = _load(con, [g["event_id"] for g, _ in rows]) if rows else {}
    for g, cands in rows:
        prices = known.get(g["event_id"])
        for c in cands if prices else ():
            got = _compare(prices, c, basketball)
            if got:
                c["own_prob"], c["prob"], c["adjusted"], c["cost"], c["score"] = c["prob"], got[0], got[0], 100 - got[1], got[1] / 100
                c["outside"] = {"gap": round(got[1] - 100, 1), "source": got[2]}
        if prices:
            cands.sort(key=lambda c: (c["cost"], -c["prob"]))
    return rows


def _log_gaps(con, g, basketball, now):
    """How SportyBet pays against the outside price, for every bet both sell: what My results sums up by league."""
    from . import bet_types
    prices, out = _load(con, [g["event_id"]]).get(g["event_id"]) or {}, []
    mids = ("219", "223", "225") if basketball else ("1", "10", "11", "16", "18")
    for r in con.execute(f"SELECT label, mid, spec, odesc, odds, prob, push_prob FROM picks WHERE event_id=? AND prob IS NOT NULL AND mid IN ({','.join('?' * len(mids))})", (g["event_id"], *mids)):
        got = _compare(prices, dict(r), basketball)
        if got and 1.1 <= r["odds"] <= 10:
            out.append((g["event_id"], g["tournament"], bet_types.of_market(con, g["event_id"], r["mid"]) or "", r["label"], r["odds"], round(got[1] - 100, 2), now))
    con.execute("DELETE FROM outside_gap WHERE event_id=?", (g["event_id"],))
    con.executemany("INSERT OR REPLACE INTO outside_gap VALUES(?,?,?,?,?,?,?)", out)


def summary(con):
    """[{league, type, games, bets, gap, best}]: how much less SportyBet pays on average, by league and type, the best paid first."""
    from . import bet_types
    return [{"league": r["league"], "type": bet_types.NAMES.get(r["type"], r["type"]), "games": r["games"], "bets": r["bets"], "gap": r["gap"], "fair": r["fair"]}
            for r in con.execute(f"SELECT league, type, COUNT(DISTINCT event_id) AS games, COUNT(*) AS bets, AVG(gap) AS gap, 1.0 * SUM(gap >= {SAME}) / COUNT(*) AS fair "
                                 "FROM outside_gap GROUP BY league, type ORDER BY gap DESC LIMIT 40")]


def in_words(o):
    """What the card says."""
    if not o:
        return "No outside price for this bet."
    n = abs(o["gap"])
    who = "Pinnacle, the sharpest bookmaker," if o["source"] == "Pinnacle" else o["source"]
    if o["gap"] >= 1:
        return f"SportyBet pays {n:.0f}% more than {who} says is fair."
    if o["gap"] >= SAME:
        return f"SportyBet pays about what {who} says is fair."
    return f"SportyBet pays {n:.0f}% less than {who} says is fair."


def rank(c):
    """0 for a bet the outside price backs, 1 without an outside price, 2 for one that pays too little."""
    return 1 if not c.get("outside") else 0 if c["outside"]["gap"] >= SAME else 2
