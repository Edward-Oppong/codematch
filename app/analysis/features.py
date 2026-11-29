"""Chronological, leak-free feature store for CodeMatch 3.0.

All features for a match on `before_date` (ISO YYYY-MM-DD) are computed strictly
from historical_matches with `match_date < before_date`.
"""
import datetime
import re


_STRIP_SUFFIX = re.compile(r"\b(fc|cf|sc|ac|afc)\b", re.I)

# Common cross-source aliases (SportyBet / UEFA <-> football-data.co.uk)
COMMON_ALIASES = {
    "manchester united": "Man United",
    "manchester utd": "Man United",
    "man utd": "Man United",
    "manchester city": "Man City",
    "man city": "Man City",
    "tottenham hotspur": "Tottenham",
    "spurs": "Tottenham",
    "wolverhampton wanderers": "Wolves",
    "wolverhampton": "Wolves",
    "newcastle united": "Newcastle",
    "west ham united": "West Ham",
    "brighton and hove albion": "Brighton",
    "brighton & hove albion": "Brighton",
    "nottingham forest": "Nott'm Forest",
    "nottm forest": "Nott'm Forest",
    "leicester city": "Leicester",
    "leeds united": "Leeds",
    "bayern munich": "Bayern Munich",
    "fc bayern munich": "Bayern Munich",
    "fc bayern munchen": "Bayern Munich",
    "borussia dortmund": "Dortmund",
    "bayer leverkusen": "Leverkusen",
    "rb leipzig": "RB Leipzig",
    "atletico madrid": "Ath Madrid",
    "athletic bilbao": "Ath Bilbao",
    "athletic club": "Ath Bilbao",
    "real sociedad": "Sociedad",
    "inter milan": "Inter",
    "internazionale": "Inter",
    "ac milan": "Milan",
    "paris saint-germain": "Paris SG",
    "paris saint germain": "Paris SG",
    "psg": "Paris SG",
}


def normalize_team(name: str, con=None) -> str:
    """Resolve team name via team_aliases, built-in COMMON_ALIASES, and suffix cleanup."""
    raw = " ".join((name or "").split())
    if not raw:
        return ""
    if con is not None:
        row = con.execute(
            "SELECT canonical_name FROM team_aliases WHERE lower(alias) = lower(?)",
            (raw,),
        ).fetchone()
        if row:
            return row["canonical_name"]
    low = raw.lower()
    if low in COMMON_ALIASES:
        return COMMON_ALIASES[low]
    cleaned = _STRIP_SUFFIX.sub("", raw)
    cleaned = " ".join(cleaned.split()) or raw
    if cleaned.lower() in COMMON_ALIASES:
        return COMMON_ALIASES[cleaned.lower()]
    if con is not None:
        # Fallback: match against existing teams in historical_matches (case-insensitive / substring)
        hit = con.execute(
            """SELECT home_team FROM historical_matches
               WHERE lower(home_team) = lower(?) OR lower(home_team) = lower(?)
               LIMIT 1""",
            (raw, cleaned),
        ).fetchone()
        if hit:
            return hit["home_team"]
    return cleaned


def add_team_alias(con, alias: str, canonical_name: str) -> None:
    """Store a mapping from a bookmaker/source alias to a canonical team name."""
    con.execute(
        "INSERT OR REPLACE INTO team_aliases(alias, canonical_name) VALUES(?, ?)",
        (alias.strip(), canonical_name.strip()),
    )
    con.commit()


def _parse_iso(d: str) -> datetime.date:
    return datetime.date.fromisoformat(d)


def team_form(con, team: str, before_date: str, n: int = 5, venue: str | None = None) -> dict:
    """Rolling form for `team` from the last `n` matches strictly before `before_date`.
    venue: None (all matches), 'home' (only home matches), or 'away' (only away matches)."""
    canon = normalize_team(team, con)
    if venue == "home":
        sql = """SELECT * FROM historical_matches
                 WHERE home_team = ? AND match_date < ?
                 ORDER BY match_date DESC LIMIT ?"""
        params = (canon, before_date, n)
    elif venue == "away":
        sql = """SELECT * FROM historical_matches
                 WHERE away_team = ? AND match_date < ?
                 ORDER BY match_date DESC LIMIT ?"""
        params = (canon, before_date, n)
    else:
        sql = """SELECT * FROM historical_matches
                 WHERE (home_team = ? OR away_team = ?) AND match_date < ?
                 ORDER BY match_date DESC LIMIT ?"""
        params = (canon, canon, before_date, n)

    rows = con.execute(sql, params).fetchall()
    if not rows:
        return {
            "played": 0, "gf_avg": None, "ga_avg": None, "pts_avg": None,
            "shots_avg": None, "sot_avg": None, "corners_avg": None, "rest_days": None,
        }

    gf = ga = pts = 0
    shots, sot, corners = [], [], []
    for r in rows:
        is_home = r["home_team"] == canon
        g_for = r["fthg"] if is_home else r["ftag"]
        g_ag = r["ftag"] if is_home else r["fthg"]
        gf += g_for
        ga += g_ag
        pts += 3 if g_for > g_ag else (1 if g_for == g_ag else 0)

        s_val = r["hs"] if is_home else r["as_"]
        if s_val is not None:
            shots.append(s_val)
        st_val = r["hst"] if is_home else r["ast"]
        if st_val is not None:
            sot.append(st_val)
        c_val = r["hc"] if is_home else r["ac"]
        if c_val is not None:
            corners.append(c_val)

    k = len(rows)
    last_date = _parse_iso(rows[0]["match_date"])
    target_date = _parse_iso(before_date)
    rest_days = max(0, (target_date - last_date).days)

    return {
        "played": k,
        "gf_avg": round(gf / k, 4),
        "ga_avg": round(ga / k, 4),
        "pts_avg": round(pts / k, 4),
        "shots_avg": round(sum(shots) / len(shots), 4) if shots else None,
        "sot_avg": round(sum(sot) / len(sot), 4) if sot else None,
        "corners_avg": round(sum(corners) / len(corners), 4) if corners else None,
        "rest_days": rest_days,
    }


def league_baseline(con, league_code: str, before_date: str) -> dict:
    """Average home/away goals in `league_code` strictly prior to `before_date`."""
    row = con.execute(
        """SELECT COUNT(*) AS n, AVG(fthg) AS avg_hg, AVG(ftag) AS avg_ag
           FROM historical_matches
           WHERE league_code = ? AND match_date < ?""",
        (league_code, before_date),
    ).fetchone()
    n = row["n"] or 0
    if n == 0:
        return {"n": 0, "avg_home_goals": 1.45, "avg_away_goals": 1.15, "home_adv": 1.26}
    avg_hg = float(row["avg_hg"])
    avg_ag = float(row["avg_ag"])
    return {
        "n": n,
        "avg_home_goals": round(avg_hg, 4),
        "avg_away_goals": round(avg_ag, 4),
        "home_adv": round(avg_hg / max(0.2, avg_ag), 4),
    }


def match_features(
    con,
    league_code: str,
    home_team: str,
    away_team: str,
    match_date: str,
    window: int = 5,
) -> dict:
    """Build a complete leak-free feature vector for an upcoming or historical match."""
    home = normalize_team(home_team, con)
    away = normalize_team(away_team, con)
    return {
        "league_code": league_code,
        "match_date": match_date,
        "home_team": home,
        "away_team": away,
        "baseline": league_baseline(con, league_code, match_date),
        "home_all": team_form(con, home, match_date, n=window, venue=None),
        "away_all": team_form(con, away, match_date, n=window, venue=None),
        "home_venue": team_form(con, home, match_date, n=window, venue="home"),
        "away_venue": team_form(con, away, match_date, n=window, venue="away"),
    }
