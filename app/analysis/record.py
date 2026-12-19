"""The track record: every suggestion is written down before kick-off and checked against the final score."""
import time

from . import devig, settle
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


def clv_summary(con):
    """Compare entry odds of shown picks against the latest pre-kickoff closing snapshot (Section 08).
    Returns {n_shown, n_tracked, beat, beat_pct, avg_clv_pct, avg_prob_shift_pp, t_stat, n_required}."""
    rows = con.execute("SELECT event_id, label, start_ms, odds, prob FROM shown_picks").fetchall()
    if not rows:
        return {
            "n_shown": 0, "n_tracked": 0, "beat": 0, "beat_pct": 0.0,
            "avg_clv_pct": 0.0, "avg_prob_shift_pp": 0.0, "t_stat": 0.0, "n_required": None,
        }
    ratios, shifts, beat = [], [], 0
    for r in rows:
        entry_o = r["odds"]
        if not entry_o or entry_o <= 1.0:
            continue
        eid, lbl, start_ms = r["event_id"], r["label"], r["start_ms"]
        if start_ms:
            h = con.execute(
                "SELECT odds FROM history WHERE event_id=? AND label=? AND ts <= ? ORDER BY ts DESC LIMIT 1",
                (eid, lbl, float(start_ms) / 1000.0),
            ).fetchone()
        else:
            h = con.execute(
                "SELECT odds FROM history WHERE event_id=? AND label=? ORDER BY ts DESC LIMIT 1",
                (eid, lbl),
            ).fetchone()
        close_o = float(h[0]) if h and h[0] and h[0] > 1.0 else None
        if close_o is None:
            continue
        ratio = (float(entry_o) / close_o) - 1.0
        shift_pp = ((1.0 / close_o) - (1.0 / float(entry_o))) * 100.0
        ratios.append(ratio)
        shifts.append(shift_pp)
        if float(entry_o) > close_o + 1e-4:
            beat += 1

    n_tracked = len(ratios)
    ss = devig.sample_size_check(returns=ratios) if n_tracked >= 2 else {"t_stat": 0.0, "n_required": None}
    return {
        "n_shown": len(rows),
        "n_tracked": n_tracked,
        "beat": beat,
        "beat_pct": round((beat / n_tracked * 100.0), 1) if n_tracked else 0.0,
        "avg_clv_pct": round((sum(ratios) / n_tracked * 100.0), 2) if n_tracked else 0.0,
        "avg_prob_shift_pp": round((sum(shifts) / n_tracked), 2) if n_tracked else 0.0,
        "t_stat": ss["t_stat"],
        "n_required": ss["n_required"],
    }
