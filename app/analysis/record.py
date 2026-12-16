"""The track record: every suggestion is written down before kick-off and checked against the final score."""
import time

from . import settle
from .. import store


def remember(con, picks, sport, now_ms):
    """Keep the first version of each suggestion shown before its game started."""
    rows = [(c["event_id"], c["label"], sport, c["home"], c["away"], c["start_ms"], c["mid"], c["spec"],
             c["odesc"], c["verdict"], c["odds"], c["prob"], c["adjusted"], int(time.time()))
            for c in picks if (c["start_ms"] or 0) > now_ms]
    con.executemany(f"INSERT OR IGNORE INTO shown_picks VALUES({','.join('?' * 14)})", rows)
    con.commit()


def summary(con):
    """{'strong' / 'all': {won, lost, expected}} over settled suggestions, and the games still awaiting a score.
    'expected' is how many SportyBet's own chances said would win, so the two can be compared."""
    results, periods = store.results(con), store.result_periods(con)
    groups = {k: {"won": 0, "lost": 0, "expected": 0.0} for k in ("strong", "all")}
    waiting = {}
    started = int(time.time() * 1000) - settle.AFTER_KICKOFF_MS
    for r in con.execute("SELECT * FROM shown_picks"):
        leg = {"match": f'{r["home"]} v {r["away"]}', "market_id": r["mid"], "specifier": r["spec"],
               "pick": r["odesc"], "market": r["label"].split(": ", 1)[0],
               "sport_id": "sr:sport:2" if r["sport"] == "bb" else "sr:sport:1"}
        status = settle.leg_status(leg, results.get(r["event_id"]), periods=periods.get(r["event_id"]))
        if status == "pending" and (r["start_ms"] or 0) < started:
            waiting[r["event_id"]] = leg["match"]
        if status not in ("won", "lost"):
            continue
        for key in ("all", "strong") if r["verdict"] == "STRONG" else ("all",):
            groups[key][status] += 1
            groups[key]["expected"] += r["prob"]
    return groups, waiting
