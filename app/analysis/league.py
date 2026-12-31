"""What the AI is told about the league of a game: what SportyBet keeps there, how much home and away teams score, and, only once there are enough of
them, how our own picks did. A handful of results is luck, so nothing is said about fewer than ENOUGH."""


ENOUGH = 100           # settled picks of ours in one league before the AI hears of them
MIN_GAMES = 30         # games in the league table before its averages are quoted


def about(con, event_id, sport_id):
    row = con.execute("SELECT tournament_id FROM events WHERE event_id=? UNION SELECT tournament_id FROM fixtures WHERE event_id=?", (event_id, event_id)).fetchone()
    tid = row["tournament_id"] if row else None
    if not tid:
        return None
    out, bb = {}, sport_id == "sr:sport:2"
    cut = con.execute("SELECT AVG(cut) AS c FROM fixtures WHERE tournament_id=? AND cut IS NOT NULL", (tid,)).fetchone()["c"]
    if cut is not None:
        out["sportybet_keeps_of_100"] = round(cut)
    t = con.execute("SELECT SUM(played_home) AS n, SUM(gf_home) AS h, SUM(ga_home) AS a FROM league_standings WHERE tournament_id=?", (tid,)).fetchone()
    if t["n"] and t["n"] >= MIN_GAMES and t["h"] is not None and t["a"] is not None:
        what = "points" if bb else "goals"
        out[f"home_teams_score_{what}"], out[f"away_teams_score_{what}"] = round(t["h"] / t["n"], 1), round(t["a"] / t["n"], 1)
    ours = _ours(con, tid)
    if ours:
        out["our_picks"] = ours
    return out or None


def _ours(con, tid):
    from . import record
    ids = [r["event_id"] for r in con.execute("SELECT s.event_id FROM shown_picks s JOIN events e ON e.event_id=s.event_id WHERE e.tournament_id=? AND e.start_ms<?",
                                              (tid, _now()))]
    if len(ids) < ENOUGH:
        return None
    got = [(r, st) for r, st in record.outcomes(con, "WHERE event_id IN (SELECT event_id FROM events WHERE tournament_id='" + str(tid).replace("'", "''") + "')") if st in ("won", "lost")]
    if len(got) < ENOUGH:
        return None
    return {"settled": len(got), "won_pct": round(100 * sum(st == "won" for _, st in got) / len(got)), "odds_promised_pct": round(100 * sum(r["prob"] for r, _ in got) / len(got))}


def _now():
    import time
    return int(time.time() * 1000)
