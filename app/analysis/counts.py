"""Corners and cards of finished games, from football-data.co.uk: free files, one a league and season, for 21 European divisions. Only its results
are read. They settle the corner and card bets that a score cannot."""
import csv
import io
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from .. import store
from . import activity, names

URL = "https://www.football-data.co.uk/mmz4281/{season}/{code}.csv"
FILES = {"17": "E0", "18": "E1", "24": "E2", "25": "E3", "36": "SC0", "35": "D1", "44": "D2", "23": "I1", "53": "I2", "8": "SP1", "54": "SP2", "34": "F1", "182": "F2",
         "37": "N1", "38": "B1", "238": "P1", "52": "T1", "185": "G1"}
AGAIN = 12 * 3600
WAIT = 20 * 3600 * 1000          # the files follow a day or so after the game


def season(ms):
    d = datetime.fromtimestamp(ms / 1000, timezone.utc)
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def wanted(con):
    """{(file, season): [game]} of finished games with a corner or card bet kept and no counts yet."""
    out, now = {}, int(time.time() * 1000)
    for r in con.execute("SELECT DISTINCT e.event_id, e.tournament_id, e.home, e.away, e.start_ms FROM (SELECT event_id FROM type_log WHERE type IN ('corners', 'cards') "
                         "UNION SELECT event_id FROM selections WHERE market LIKE '%corner%' OR market LIKE '%booking%' OR market LIKE '%card%' "
                         "UNION SELECT event_id FROM shown_picks WHERE label LIKE '%corner%' OR label LIKE '%booking%' OR label LIKE '%card%') t JOIN events e ON e.event_id=t.event_id "
                         "LEFT JOIN match_counts m ON m.event_id=t.event_id WHERE m.event_id IS NULL AND e.start_ms<? AND e.start_ms>?",
                         (now - WAIT, now - 60 * 86400000)):
        code = FILES.get(str(r["tournament_id"] or "").split(":")[-1])
        if code:
            out.setdefault((code, season(r["start_ms"])), []).append(dict(r))
    return out


def _day(text):
    for f in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(text or "", f).date()
        except ValueError:
            continue
    return None


def _int(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def read(text):
    """[{day, home, away, counts: (corners h, a, yellows h, a, reds h, a)}] of one file."""
    out = []
    for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        day, n = _day(r.get("Date")), tuple(_int(r.get(k)) for k in ("HC", "AC", "HY", "AY", "HR", "AR"))
        if day and r.get("HomeTeam") and all(x is not None for x in n):
            out.append({"day": day, "home": r["HomeTeam"], "away": r["AwayTeam"], "counts": n})
    return out


def _download(code, year):
    with urllib.request.urlopen(urllib.request.Request(URL.format(season=year, code=code), headers={"User-Agent": "CodeMatch/1.0"}), timeout=20) as r:
        return r.read().decode("utf-8", errors="replace")


def refresh(con):
    """Get the counts that are wanted, each file at most twice a day. Returns how many games were filled in."""
    todo = {k: g for k, g in wanted(con).items() if time.time() - (store.get_blob(con, f"counts_at:{k[0]}{k[1]}") or [{}])[0].get("ts", 0) > AGAIN}
    if not todo:
        return 0
    aid, n, trouble = activity.start(con, "counts", f"Getting corners and cards for {sum(map(len, todo.values()))} finished games", "football-data.co.uk"), 0, None
    for (code, year), games in todo.items():
        store.put_blob(con, f"counts_at:{code}{year}", "meta", {"ts": int(time.time())})
        con.commit()
        try:
            rows = read(_download(code, year))
        except (urllib.error.URLError, TimeoutError, OSError):
            trouble = "football-data.co.uk could not be reached"
            continue
        for g in games:
            day = datetime.fromtimestamp(g["start_ms"] / 1000, timezone.utc).date()
            near = [r for r in rows if abs(r["day"] - day) <= timedelta(days=1)]
            i = names.same_game(g["home"], g["away"], [(r["home"], r["away"]) for r in near])
            if i is not None:
                con.execute("INSERT OR REPLACE INTO match_counts VALUES(?,?,?,?,?,?,?,?)", (g["event_id"], *near[i]["counts"], int(time.time())))
                n += 1
        con.commit()
    activity.finish(con, aid, "error" if trouble and not n else "done", f"{n} games filled in" + (f". {trouble}." if trouble else "."))
    return n


def status(leg, counts):
    """'won', 'lost' or 'void' of a corner or card bet on the whole game, or None when these counts cannot tell. counts: a row of match_counts."""
    from . import markets
    c = markets.classify_outcome(str(leg["market_id"]), leg.get("specifier") or "", leg["pick"], tuple(leg["match"].split(" v ", 1)))
    if not c or not counts or c[0] not in ("corners", "bookings") or "1H" in c[1] or "2H" in c[1]:
        return None
    if c[0] == "bookings" and (counts["hr"] or counts["ar"]):
        return None                                  # a red card counts as one or two bookings, depending on how it came
    h, a = (counts["hc"], counts["ac"]) if c[0] == "corners" else (counts["hy"], counts["ay"])
    said = set()
    for cell in ((h, a, 0, 0), (0, 0, h, a)):         # which half they fell in must not matter
        said.add("won" if c[2](cell) else "void" if c[3] is not None and c[3](cell) else "lost")
    return said.pop() if len(said) == 1 else None
