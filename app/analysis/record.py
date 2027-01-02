"""The track record: every suggestion is written down before kick-off and checked against the final score."""
import logging
import sqlite3
import time

from . import devig, settle, words
from .. import store


COLS = "event_id, label, sport, home, away, start_ms, mid, spec, odesc, verdict, odds, prob, adjusted, shown_at, own"


def remember(con, picks, sport, now_ms, own=False):
    """Keep the first version of each suggestion shown before its game started. own: found with the person's own choice of odds or wins, not the fixed rules."""
    rows = [(c["event_id"], c["label"], sport, c["home"], c["away"], c["start_ms"], c["mid"], c["spec"],
             c["odesc"], c["verdict"], c["odds"], c["prob"], c["adjusted"], int(time.time()), int(own))
            for c in picks if (c["start_ms"] or 0) > now_ms]
    try:
        con.executemany(f"INSERT OR IGNORE INTO shown_picks({COLS}) VALUES({','.join('?' * 15)})", rows)
        con.commit()
    except sqlite3.OperationalError:            # busy: the page still opens, and its next view writes them down
        con.rollback()
        logging.getLogger("codematch").warning("The database was busy, so these suggestions were not written down this time.")


BLEND_MS = 1798934400000                 # 3 Jan 2027: from then on bets that win over 90% at odds under 1.10 are part of the plan


def outcomes(con, where=""):
    """(row, status) of every pick shown: won, lost, void, pending (no score yet) or manual (only the person can say). What he marked himself comes first,
    then the score, then the corners and cards of counts.py."""
    from . import counts
    results, periods = store.results(con), store.result_periods(con)
    marks = {(r["event_id"], r["label"]): r["status"] for r in con.execute("SELECT * FROM shown_marks")}
    counted = {r["event_id"]: dict(r) for r in con.execute("SELECT * FROM match_counts")}
    for r in con.execute(f"SELECT * FROM shown_picks {where}").fetchall():
        leg = {"match": f'{r["home"]} v {r["away"]}', "market_id": r["mid"], "specifier": r["spec"], "pick": r["odesc"], "market": r["label"].split(": ", 1)[0],
               "sport_id": "sr:sport:2" if r["sport"] == "bb" else "sr:sport:1"}
        status = marks.get((r["event_id"], r["label"])) or settle.leg_status(leg, results.get(r["event_id"]), periods=periods.get(r["event_id"]))
        if status == "manual":
            status = counts.status(leg, counted.get(r["event_id"])) or "manual"
        yield r, status


def mark(con, event_id, label, status):
    """The person says how a pick ended. An empty status takes that back."""
    con.execute("DELETE FROM shown_marks WHERE event_id=? AND label=?", (event_id, label))
    if status in ("won", "lost", "void"):
        con.execute("INSERT INTO shown_marks SELECT event_id, label, ? FROM shown_picks WHERE event_id=? AND label=?", (status, event_id, label))
    con.commit()


def picks(con, now_ms, days=14):
    """The picks shown for games that have started, by day, the newest first: [{day, rows, n, won, promised, back}]. back: what 100 on each settled pick gave back."""
    results = store.results(con)
    marks = {(r["event_id"], r["label"]) for r in con.execute("SELECT * FROM shown_marks")}
    by_day = {}
    for r, status in outcomes(con, f"WHERE start_ms>{int(now_ms) - days * 86400000} AND start_ms<={int(now_ms)} ORDER BY start_ms DESC, home"):
        s = results.get(r["event_id"])
        over = (r["start_ms"] or 0) + settle.AFTER_KICKOFF_MS < now_ms
        by_day.setdefault(time.strftime("%d/%m/%Y", time.gmtime(r["start_ms"] / 1000)), []).append(
            {**dict(r), "match": f'{r["home"]} v {r["away"]}', "status": status if over or status in ("won", "lost", "void") else "playing", "marked": (r["event_id"], r["label"]) in marks,
             "score": f"{s[0] + s[2]}:{s[1] + s[3]}" if s else None, "say": words.say(r["label"], r["home"], r["away"], dict(r), r["sport"] == "bb")})
    out = []
    for day, rows in by_day.items():
        done = [x for x in rows if x["status"] in ("won", "lost")]
        paid = [x for x in rows if x["status"] in ("won", "lost", "void") and x["odds"]]
        out.append({"day": day, "rows": rows, "n": len(done), "won": sum(x["status"] == "won" for x in done), "promised": sum(x["prob"] or 0 for x in done),
                    "back": sum(100 * x["odds"] if x["status"] == "won" else 100 if x["status"] == "void" else 0 for x in paid) / len(paid) if paid else None})
    return out


def fetched_codes(con):
    """How the codes he fetched from SportyBet ended: {n, won, promised, back per 100}, or None."""
    rows = con.execute("SELECT * FROM hub_outcomes WHERE status IN ('won', 'lost')").fetchall()
    if not rows:
        return None
    return {"n": len(rows), "won": sum(r["status"] == "won" for r in rows), "promised": sum(r["prob"] or 0 for r in rows), "back": sum(100 * (r["multiplier"] or 0) for r in rows if r["status"] == "won") / len(rows)}


def summary(con):
    """{'strong' / 'all': {won, lost, expected}} over settled suggestions, and the games still awaiting a score.
    'expected' is how many SportyBet's own chances said would win, so the two can be compared."""
    groups = {k: {"won": 0, "lost": 0, "expected": 0.0, "back": 0.0} for k in ("strong", "all", "normal", "own")}
    waiting, periods = {}, store.result_periods(con)
    started = int(time.time() * 1000) - settle.AFTER_KICKOFF_MS
    for r, status in outcomes(con):
        if status == "pending" and (r["start_ms"] or 0) < started:
            waiting[r["event_id"]] = f'{r["home"]} v {r["away"]}'
        if status == "manual" and r["sport"] == "bb" and r["event_id"] not in periods:          # the score came without its quarters: asked for once more
            waiting[r["event_id"]] = f'{r["home"]} v {r["away"]}'
        if status not in ("won", "lost"):
            continue
        for key in ("all", *(("strong",) if r["verdict"] == "STRONG" else ()), *(("own",) if r["own"] else ("normal",) if r["odds"] and (r["odds"] >= 1.10 or r["start_ms"] >= BLEND_MS) else ())):
            groups[key][status] += 1
            groups[key]["back"] += 100 * (r["odds"] or 0) if status == "won" else 0
            groups[key]["expected"] += r["prob"]
    return groups, waiting


CLOSE_WINDOW_S = 3 * 3600       # a price counts as the closing one when it was fetched this close to kick-off
T_NEEDED = 2.33                 # the note's test: luck alone gets here about 1 time in 100
MIN_CLOSES, MIN_RESULTS = 50, 100


def _closes(con):
    """Shown picks whose odds were fetched again shortly before kick-off:
    [{verdict, entry, close, value}]. value is what the pick was worth per 1 staked at the closing chance, less 1. A pick
    whose odds were never looked at again near kick-off says nothing, so it is left out rather than counted as unchanged."""
    out = []
    for r in con.execute("""SELECT s.event_id, s.label, s.verdict, s.odds, s.start_ms, s.shown_at, e.saved_at, p.push_prob
                            FROM shown_picks s LEFT JOIN events e ON e.event_id = s.event_id
                            LEFT JOIN picks p ON p.event_id = s.event_id AND p.label = s.label
                            WHERE s.odds > 1 AND s.start_ms > 0 ORDER BY s.shown_at DESC LIMIT 5000""").fetchall():
        start = r["start_ms"] / 1000.0
        h = con.execute("SELECT odds, prob, ts FROM history WHERE event_id=? AND label=? AND ts <= ? ORDER BY ts DESC LIMIT 1",
                        (r["event_id"], r["label"], start)).fetchone()
        if not h or not h["odds"] or h["odds"] <= 1:
            continue
        looked = max([h["ts"]] + ([r["saved_at"]] if r["saved_at"] and r["saved_at"] <= start else []))      # unchanged odds add no history
        if looked < start - CLOSE_WINDOW_S or looked <= (r["shown_at"] or 0):
            continue
        out.append({"verdict": r["verdict"], "entry": float(r["odds"]), "close": float(h["odds"]),
                    "value": float(r["odds"]) * h["prob"] + (r["push_prob"] or 0.0) - 1.0 if h["prob"] else None})
    return out


def clv_summary(con):
    """How the odds of shown picks compare with the closing price, the last one fetched in the 3 hours before kick-off.
    Returns {n_shown, n_tracked, beat, beat_pct, avg_clv_pct, avg_prob_shift_pp, avg_value_pct, t_stat, n_required}."""
    n_shown, rows = con.execute("SELECT COUNT(*) FROM shown_picks").fetchone()[0], _closes(con)
    n = len(rows)
    ratios = [r["entry"] / r["close"] - 1.0 for r in rows]
    values = [r["value"] for r in rows if r["value"] is not None]
    ss = devig.sample_size_check(returns=ratios) if n >= 2 else {"t_stat": 0.0, "n_required": None}
    mean = lambda x: sum(x) / len(x) if x else 0.0
    beat = sum(r["entry"] > r["close"] + 1e-4 for r in rows)
    return {"n_shown": n_shown, "n_tracked": n, "beat": beat, "beat_pct": round(100.0 * beat / n, 1) if n else 0.0,
            "avg_clv_pct": round(100 * mean(ratios), 2),
            "avg_prob_shift_pp": round(100 * mean([1 / r["close"] - 1 / r["entry"] for r in rows]), 2),
            "avg_value_pct": round(100 * mean(values), 2), "t_stat": ss["t_stat"], "n_required": ss["n_required"]}


def proof(con):
    """Whether the strong picks have shown a real edge, by either test, each against luck:
    closing prices (steadier, so they tell sooner) or money won and lost at the odds shown.
    {ok, closes, close_t, results, result_t}"""
    values = [r["value"] for r in _closes(con) if r["verdict"] == "STRONG" and r["value"] is not None]
    results, periods, money = store.results(con), store.result_periods(con), []
    for r in con.execute("SELECT * FROM shown_picks WHERE verdict = 'STRONG'"):
        status = settle.leg_status({"match": f'{r["home"]} v {r["away"]}', "market_id": r["mid"], "specifier": r["spec"], "pick": r["odesc"],
                                    "market": r["label"].split(": ", 1)[0], "sport_id": "sr:sport:2" if r["sport"] == "bb" else "sr:sport:1"},
                                   results.get(r["event_id"]), periods=periods.get(r["event_id"]))
        if status in ("won", "lost") and r["odds"]:
            money.append(r["odds"] - 1.0 if status == "won" else -1.0)
    t = lambda x: devig.sample_size_check(returns=x)["t_stat"] if len(x) >= 2 else 0.0
    close_t, result_t = t(values), t(money)
    return {"ok": (len(values) >= MIN_CLOSES and close_t >= T_NEEDED) or (len(money) >= MIN_RESULTS and result_t >= T_NEEDED),
            "closes": len(values), "close_t": close_t, "results": len(money), "result_t": result_t,
            "min_closes": MIN_CLOSES, "min_results": MIN_RESULTS}


def closing_soon(con, now_ms, k=40):
    """[(event id, match)] of shown picks that kick off within 3 hours and whose odds were not fetched in the last half
    hour: fetching them now records the closing price."""
    return [(r["event_id"], f'{r["home"]} v {r["away"]}') for r in con.execute(
        """SELECT DISTINCT s.event_id, s.home, s.away, s.start_ms FROM shown_picks s JOIN events e ON e.event_id = s.event_id
           WHERE s.start_ms > ? AND s.start_ms <= ? AND e.saved_at < ? ORDER BY s.start_ms LIMIT ?""",
        (now_ms, now_ms + CLOSE_WINDOW_S * 1000, now_ms / 1000 - 1800, k))]


BANDS = ((0.0, 0.6, "under 60%"), (0.6, 0.7, "60 to 70%"), (0.7, 0.8, "70 to 80%"), (0.8, 0.9, "80 to 90%"), (0.9, 1.01, "90% and over"))


def calibration(con):
    """Settled suggestions grouped by the chance they were shown with: how many won against how many the chance
    promised. A band that wins clearly less than it promised is a band the estimates cannot be trusted in."""
    rows = [{"band": b[2], "n": 0, "won": 0, "expected": 0.0} for b in BANDS]
    for r, status in outcomes(con):
        if status not in ("won", "lost") or not r["prob"]:
            continue
        for b, row in zip(BANDS, rows):
            if b[0] <= r["prob"] < b[1]:
                row["n"] += 1
                row["won"] += status == "won"
                row["expected"] += r["prob"]
    for row in rows:
        row["rate"] = row["won"] / row["n"] if row["n"] else None
        row["promised"] = row["expected"] / row["n"] if row["n"] else None
        row["enough"] = row["n"] >= 30        # fewer than 30 settled picks in a band says little
    return rows


def data_health(con, now_ms):
    """How well fed each layer is, in counts, so a starved layer is visible instead of silent."""
    from . import dossier
    def count(table, where=""):
        try:
            return con.execute(f"SELECT COUNT(*) FROM {table} {where}").fetchone()[0]
        except Exception:
            return 0
    ev = con.execute("SELECT event_id, home, away, COALESCE(sport_id, 'sr:sport:1') AS sport_id FROM events "
                     "WHERE start_ms > ? ORDER BY start_ms LIMIT 60", (now_ms,)).fetchall()
    with_stats, gaps, seen = 0, [], set()
    for e in ev:
        if dossier.build(con, e["home"], e["away"], e["sport_id"], e["event_id"]).get("found"):
            with_stats += 1
            continue
        for d in dossier.diagnose(con, e["home"], e["away"], e["sport_id"]):
            if not d["found"] and (d["team"], e["sport_id"]) not in seen and len(gaps) < 12:
                seen.add((d["team"], e["sport_id"]))
                gaps.append({**d, "sport_id": e["sport_id"]})
    return {"upcoming": len(ev), "with_stats": with_stats, "gaps": gaps,
            "form_teams": count("team_form_cache"), "standings": count("league_standings"), "h2h": count("h2h_cache"),
            "settled_games": count("results"), "shown": count("shown_picks"), "groq_verdicts": count("llm_log")}


def by_type(con):
    """What the best bet of each type of bet did, over every fetched game, shown or not: [{name, n, won, promised, back, waiting}], most settled
    first. The score settles goals, winners, halves and points; corners and cards come from counts.py. Team stats and players wait."""
    from . import bet_types, counts
    counted = {r["event_id"]: dict(r) for r in con.execute("SELECT * FROM match_counts")}
    results, periods, out = store.results(con), store.result_periods(con), {}
    for r in con.execute("SELECT t.*, e.home, e.away, e.sport_id FROM type_log t JOIN events e ON e.event_id=t.event_id WHERE e.start_ms<?", (int(time.time() * 1000),)):
        d = out.setdefault(r["type"], {"name": bet_types.NAMES.get(r["type"], r["type"]), "n": 0, "won": 0, "promised": 0.0, "back": 0.0, "waiting": 0})
        leg = {"match": f'{r["home"]} v {r["away"]}', "market_id": r["mid"], "specifier": r["spec"], "pick": r["odesc"], "market": r["label"].split(": ", 1)[0],
               "sport_id": r["sport_id"] or "sr:sport:1"}
        st = settle.leg_status(leg, results.get(r["event_id"]), periods=periods.get(r["event_id"]))
        if r["type"] in ("corners", "cards"):
            st = counts.status(leg, counted.get(r["event_id"]))
        if st not in ("won", "lost", "void"):
            d["waiting"] += 1
            continue
        d["n"] += 1
        d["won"] += st == "won"
        d["promised"] += r["prob"]
        d["back"] += 100 * r["odds"] if st == "won" else 100 if st == "void" else 0
    return sorted(({**d, "promised": d["promised"] / d["n"] if d["n"] else None, "back": d["back"] / d["n"] if d["n"] else None} for d in out.values()), key=lambda d: -d["n"])


def groq_scorecard(con):
    """Groq against the plain rules, on settled games. For every logged decision: what the program's first pick did,
    and what Groq's choice did. A pass counts as right when the first pick lost, and as a miss when it won.
    back: what came back per 100 staked, the same on every game, from the program's first picks and from Groq's choices."""
    results, periods = store.results(con), store.result_periods(con)
    cache = {}

    def status(eid, label):
        if not label:
            return None
        key = (eid, label)
        if key not in cache:
            r = con.execute("SELECT p.mid, p.spec, p.odesc, e.home, e.away, e.sport_id FROM picks p JOIN events e ON e.event_id = p.event_id "
                            "WHERE p.event_id = ? AND p.label = ?", (eid, label)).fetchone()
            if not r:
                cache[key] = None
            else:
                leg = {"match": f'{r["home"]} v {r["away"]}', "market_id": r["mid"], "specifier": r["spec"], "pick": r["odesc"],
                       "market": label.split(": ", 1)[0], "sport_id": r["sport_id"] or "sr:sport:1"}
                cache[key] = settle.leg_status(leg, results.get(eid), periods=periods.get(eid))
        return cache[key]

    card = {"agreed_won": 0, "agreed_lost": 0, "pass_right": 0, "pass_missed": 0, "swap_right": 0, "swap_wrong": 0, "swap_same": 0}
    try:
        have = {r["name"] for r in con.execute("PRAGMA table_info(llm_log)")}
        odds = "MAX(first_odds) fo, MAX(choice_odds) co" if "first_odds" in have else "NULL fo, NULL co"
        rows = con.execute(f"SELECT event_id, choice_label, first_label, {odds} FROM llm_log WHERE first_label IS NOT NULL AND COALESCE(task, '')<>'unused' "
                           "GROUP BY event_id, choice_label, first_label").fetchall()
    except Exception:
        return {**card, "n": 0, "back": None}
    sys_back, ai_back = [], []
    for r in rows:
        first = status(r["event_id"], r["first_label"])
        chose = status(r["event_id"], r["choice_label"]) if r["choice_label"] else None
        if first not in ("won", "lost"):
            continue
        if r["fo"]:
            sys_back.append(100 * r["fo"] if first == "won" else 0)
            if r["co"] and chose in ("won", "lost"):
                ai_back.append(100 * r["co"] if chose == "won" else 0)
        if not r["choice_label"]:
            card["pass_right" if first == "lost" else "pass_missed"] += 1
        elif r["choice_label"] == r["first_label"]:
            card["agreed_won" if first == "won" else "agreed_lost"] += 1
        elif chose in ("won", "lost"):
            if chose == first:
                card["swap_same"] += 1
            else:
                card["swap_right" if chose == "won" else "swap_wrong"] += 1
    card["n"] = sum(card.values())
    mean = lambda x: round(sum(x) / len(x), 1) if x else None
    card["back"] = {"system": mean(sys_back), "ai": mean(ai_back), "games": len(sys_back), "ai_games": len(ai_back)} if sys_back else None
    return card
