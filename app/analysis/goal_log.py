"""Our own goal log: who scored in every finished league game, and when, from the season file the stats service sends once a league. The same
file has the scores by SportyBet's own match numbers, so bets settle without another fetch."""
import re
import time

from . import names

_GOAL = re.compile(r"(\d+):(\d+) \((\d+)(?:\+\d+)?\.\)\s*([^,]*)")
LAST = 5


def goals(comment, home_id, away_id):
    """[(team id, player, minute, own goal, penalty)] from '1:0 (15.) K.Havertz, 1:1 (56.) G.Donnarumma (og)'."""
    out, h, a = [], 0, 0
    for x, y, minute, who in _GOAL.findall(comment or ""):
        x, y = int(x), int(y)
        team = home_id if x > h else away_id if y > a else None
        h, a = x, y
        own, pen = "(og)" in who, "(pen)" in who
        who = re.sub(r"\s*\((og|pen)\)", "", who).strip()
        if team and who:
            out.append((team, who, int(minute), int(own), int(pen)))
    return out


def save(con, parsed):
    """Keep the goals of the season and the scores of games CodeMatch knows. Returns how many scores were new."""
    sid, rows, new = parsed["season_id"], [], 0
    known = {r[0] for r in con.execute("SELECT event_id FROM events UNION SELECT event_id FROM type_log")}
    have = {r[0] for r in con.execute("SELECT event_id FROM results")}
    for m in parsed.get("log") or []:
        for team, who, minute, own, pen in goals(m["comment"], m["home"], m["away"]):
            rows.append((sid, m["id"], m["at"], team, names.player(who), who, minute, own, pen))
        rows.append((sid, m["id"], m["at"], m["home"], "", "", None, 0, 0))            # that the game was played, goals or not
        rows.append((sid, m["id"], m["at"], m["away"], "", "", None, 0, 0))
        eid = f"sr:match:{m['id']}"
        if m.get("half") and eid in known and eid not in have:
            (h, a), (h1, a1) = m["score"], m["half"]
            if h >= h1 and a >= a1:
                con.execute("INSERT OR REPLACE INTO results VALUES(?,?,?,?,?,?)", (eid, h1, a1, h - h1, a - a1, int(time.time())))
                new += 1
    con.execute("DELETE FROM season_goals WHERE season_id=?", (sid,))
    con.executemany("INSERT INTO season_goals VALUES(?,?,?,?,?,?,?,?,?)", rows)
    return new


def recent(con, team_id, n=LAST):
    """(games looked at, {player key: games he scored in}) over the last n league games of a team."""
    ids = [r["match_id"] for r in con.execute("SELECT match_id, MAX(at) AS at FROM season_goals WHERE team_id=? AND player='' GROUP BY match_id ORDER BY at DESC LIMIT ?", (team_id, n))]
    if not ids:
        return 0, {}
    out = {}
    for r in con.execute(f"SELECT player, COUNT(DISTINCT match_id) AS n FROM season_goals WHERE team_id=? AND own=0 AND player<>'' AND match_id IN ({','.join('?' * len(ids))}) GROUP BY player",
                         (team_id, *ids)):
        out[r["player"]] = r["n"]
    return len(ids), out


def scorers(con, team_id, top, limit=4):
    """What the AI reads about the scorers of a team: ['Haaland, Erling: 16 goals in 17 games, scored in 3 of the last 5']."""
    n, form = recent(con, team_id)
    out = []
    for p in (top or [])[:limit]:
        if not p.get("goals"):
            continue
        said = f"{p['name']}: {p['goals']} goals in {p.get('matches') or '?'} games"
        if p.get("penalties"):
            said += f", {p['penalties']} from penalties"
        if n:
            said += f", scored in {form.get(names.player(p['name']), 0)} of the last {n}"
        out.append(said)
    return out


def about(con, team_id, top, player):
    """One player of a bet: his goals this season and lately, or that he has not scored. None when the team's goals are not known."""
    n, form = recent(con, team_id)
    k = names.player(player)
    p = next((x for x in top or [] if names.player(x.get("name")) == k), None)
    total = con.execute("SELECT COUNT(*) AS n FROM season_goals WHERE team_id=? AND own=0 AND player=?", (team_id, k)).fetchone()["n"]
    if not n and not p:
        return None
    said = f"{p['goals']} goals in {p['matches']} games this season" if p and p.get("matches") else f"{total} league goals this season"
    return said + (f", scored in {form.get(k, 0)} of the last {n} league games" if n else "")


def next_game(con, team, start_ms, sport_id):
    """The team's next game after this one when it comes within four days: {in_days, competition}, from SportyBet's own calendar."""
    r = con.execute("SELECT start_ms, tournament FROM fixtures WHERE sport_id=? AND (home=? OR away=?) AND start_ms>? ORDER BY start_ms LIMIT 1",
                    (sport_id, team, team, (start_ms or 0) + 3600000)).fetchone() if start_ms else None
    days = (r["start_ms"] - start_ms) / 86400000 if r else 99
    return {"in_days": round(days), "competition": r["tournament"]} if days <= 4.5 else None
