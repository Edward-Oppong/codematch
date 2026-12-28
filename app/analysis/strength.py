"""Team strength from this season's results: an Elo rating. Every team starts at 1500; beating a strong team counts for more than beating
a weak one, and a big win for more than a narrow one. The settings are the ones that did best on older seasons in the backtest of
28 Dec 2026. That test also found that the odds already hold everything this says, so it only describes a team: it never changes a chance
and never removes a bet."""
import math
import time

SETTINGS = {"fb": (20.0, 65.0), "bb": (20.0, 90.0)}        # (how far one result moves a rating, what playing at home is worth)
MIN_GAMES = 5


def ratings(matches, bb=False):
    """{team id: (rating, games)} from [(time, home id, away id, home score, away score)] in any order."""
    k, home = SETTINGS["bb" if bb else "fb"]
    r, n = {}, {}
    for _, h, a, x, y in sorted(matches):
        d = r.get(h, 1500.0) - r.get(a, 1500.0) + home
        won, expected = (1.0 if x > y else 0.5 if x == y else 0.0), 1 / (1 + 10 ** (-d / 400))
        if bb:
            lead = d if x > y else -d
            size = (abs(x - y) + 3) ** 0.8 / (7.5 + 0.006 * lead)
        else:
            size = (1 + math.log1p(abs(x - y))) / 1.5
        move = k * size * (won - expected)
        r[h], r[a] = r.get(h, 1500.0) + move, r.get(a, 1500.0) - move
        n[h], n[a] = n.get(h, 0) + 1, n.get(a, 0) + 1
    return {t: (r[t], n[t]) for t in r}


def save(con, season_id, matches, bb=False):
    got = ratings(matches, bb)
    con.executemany("INSERT OR REPLACE INTO season_strength VALUES(?,?,?,?,?)",
                    [(str(season_id), int(t), round(v, 1), n, int(time.time())) for t, (v, n) in got.items()])
    return len(got)


def of(con, team_id):
    """{rating, rank, of, average} of a team this season, or None."""
    row = con.execute("SELECT * FROM season_strength WHERE team_id=? ORDER BY fetched_at DESC LIMIT 1", (team_id,)).fetchone() if team_id else None
    if not row or row["games"] < MIN_GAMES:
        return None
    all_ = [r["rating"] for r in con.execute("SELECT rating FROM season_strength WHERE season_id=?", (row["season_id"],))]
    return {"rating": round(row["rating"]), "rank": 1 + sum(v > row["rating"] for v in all_), "of": len(all_)}
