"""Fetch match results & boxscore stats (shots, SoT, corners, cards) from ESPN's free public API."""
import datetime
import json
import urllib.request

from ...analysis.features import normalize_team

ESPN_LEAGUES = {
    "E0": ("eng.1", "Premier League"),
    "SP1": ("esp.1", "La Liga"),
    "D1": ("ger.1", "Bundesliga"),
    "I1": ("ita.1", "Serie A"),
    "F1": ("fra.1", "Ligue 1"),
    "N1": ("ned.1", "Eredivisie"),
    "P1": ("por.1", "Primeira Liga"),
    "UCL": ("uefa.champions", "UEFA Champions League"),
    "UEL": ("uefa.europa", "UEFA Europa League"),
    "MLS": ("usa.1", "MLS"),
}

SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={yyyymmdd}"
SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary?event={event_id}"


def _stat_val(stats_list: list[dict], *names: str) -> int | None:
    for s in stats_list or []:
        if s.get("name") in names:
            try:
                return int(float(s.get("displayValue")))
            except (TypeError, ValueError):
                return None
    return None


def parse_scoreboard_json(data: dict, league_code: str, season: str) -> list[dict]:
    """Parse ESPN scoreboard JSON into normalized `historical_matches` rows."""
    rows = []
    for ev in data.get("events") or []:
        comps = ev.get("competitions") or []
        if not comps:
            continue
        comp = comps[0]
        status = ((comp.get("status") or {}).get("type") or {})
        if not status.get("completed"):
            continue
        competitors = comp.get("competitors") or []
        home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not home_c or not away_c:
            continue
        try:
            fthg = int(home_c.get("score"))
            ftag = int(away_c.get("score"))
        except (TypeError, ValueError):
            continue
        raw_date = (ev.get("date") or comp.get("date") or "")[:10]
        if len(raw_date) != 10:
            continue
        h_stats = home_c.get("statistics") or []
        a_stats = away_c.get("statistics") or []
        rows.append({
            "source": "espn",
            "league_code": league_code,
            "season": season,
            "match_date": raw_date,
            "home_team": (home_c.get("team") or {}).get("shortDisplayName") or (home_c.get("team") or {}).get("displayName") or "",
            "away_team": (away_c.get("team") or {}).get("shortDisplayName") or (away_c.get("team") or {}).get("displayName") or "",
            "fthg": fthg,
            "ftag": ftag,
            "hs": _stat_val(h_stats, "totalShots", "shotsSummary"),
            "as_": _stat_val(a_stats, "totalShots", "shotsSummary"),
            "hst": _stat_val(h_stats, "shotsOnTarget"),
            "ast": _stat_val(a_stats, "shotsOnTarget"),
            "hc": _stat_val(h_stats, "wonCorners"),
            "ac": _stat_val(a_stats, "wonCorners"),
            "hy": _stat_val(h_stats, "yellowCards"),
            "ay": _stat_val(a_stats, "yellowCards"),
            "hr": _stat_val(h_stats, "redCards"),
            "ar": _stat_val(a_stats, "redCards"),
        })
    return [r for r in rows if r["home_team"] and r["away_team"]]


def _season_for_date(d: datetime.date) -> str:
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def fetch_recent(con, league_code: str = "E0", days_back: int = 7) -> int:
    """Fetch completed matches + boxscore stats for the last `days_back` days from ESPN."""
    if league_code not in ESPN_LEAGUES:
        return 0
    slug, _ = ESPN_LEAGUES[league_code]
    today = datetime.datetime.now(datetime.timezone.utc).date()
    start = today - datetime.timedelta(days=max(1, min(days_back, 30)))
    date_range = f"{start.strftime('%Y%m%d')}-{today.strftime('%Y%m%d')}"
    url = SCOREBOARD_URL.format(slug=slug, yyyymmdd=date_range)
    req = urllib.request.Request(url, headers={"User-Agent": "CodeMatch/3.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    rows = parse_scoreboard_json(data, league_code, _season_for_date(today))
    if not rows:
        return 0
    for r in rows:
        r["home_team"] = normalize_team(r["home_team"], con)
        r["away_team"] = normalize_team(r["away_team"], con)

    con.executemany(
        """INSERT INTO historical_matches(
               source, league_code, season, match_date, home_team, away_team,
               fthg, ftag, hs, as_, hst, ast, hc, ac, hy, ay, hr, ar
           ) VALUES (
               :source, :league_code, :season, :match_date, :home_team, :away_team,
               :fthg, :ftag, :hs, :as_, :hst, :ast, :hc, :ac, :hy, :ay, :hr, :ar
           )
           ON CONFLICT(league_code, match_date, home_team, away_team) DO UPDATE SET
               fthg = excluded.fthg,
               ftag = excluded.ftag,
               hs = COALESCE(excluded.hs, historical_matches.hs),
               as_ = COALESCE(excluded.as_, historical_matches.as_),
               hst = COALESCE(excluded.hst, historical_matches.hst),
               ast = COALESCE(excluded.ast, historical_matches.ast),
               hc = COALESCE(excluded.hc, historical_matches.hc),
               ac = COALESCE(excluded.ac, historical_matches.ac)""",
        rows,
    )
    con.commit()
    return len(rows)
