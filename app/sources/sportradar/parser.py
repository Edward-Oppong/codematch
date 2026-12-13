"""Parse Sportradar GISMO API responses embedded in SportyBet's stats widget.

SportyBet's match stats tabs load data from:
  https://lmt.fn.sportradar.com/common/en/Etc:UTC/gismo/<endpoint>/<id>?T=<token>

The token is session-bound and expires, so the bookmarklet fetches while the user's
browser session is live.  The app never contacts Sportradar directly.

Supported endpoints
-------------------
stats_team_lastx/{uid}       Last ~20 matches for a team (results + pre-computed form index)
stats_versus_recent/{id}/{id} Head-to-head recent results
stats_season_standings/{tid}  League table

The `form` index in stats_team_lastx is a Sportradar performance index:
  1.0 = exactly average,  >1.0 = above average,  <1.0 = below average
Windows: "3", "5", "7", "9" matches.  We use the 5-match window as the primary signal.
"""
from __future__ import annotations

import datetime
import re
import time


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------

def classify(obj: dict) -> str | None:
    """Return 'team_lastx', 'h2h', 'standings', or None."""
    if not isinstance(obj, dict):
        return None
    # GISMO wraps in {"queryUrl": ..., "doc": [...]}
    q = obj.get("queryUrl", "")
    if isinstance(q, str):
        if q.startswith("stats_match_stats"):
            return "match_stats"
        if q.startswith("stats_team_usuallineup"):
            return "usual_lineup"
        if q.startswith("stats_team_lastx"):
            return "team_lastx"
        if q.startswith("stats_versus_recent"):
            return "h2h"
        if q.startswith("stats_season_standings") or q.startswith("season_livetable"):
            return "standings"
    # Also accept unwrapped doc array elements
    docs = obj.get("doc", [])
    if docs and isinstance(docs, list):
        event = (docs[0] or {}).get("event", "")
        if "stats_match_stats" in event:
            return "match_stats"
        if "stats_team_usuallineup" in event:
            return "usual_lineup"
        if "stats_team_lastx" in event:
            return "team_lastx"
        if "stats_versus_recent" in event:
            return "h2h"
        if "stats_season_standings" in event or "season_livetable" in event or "standing" in event:
            return "standings"
    return None


def parse_match_stats(obj: dict) -> dict | None:
    """Parse Sportradar GISMO stats_match_stats/{match_id} metadata (team IDs, names, season ID)."""
    docs = obj.get("doc", [])
    if not docs:
        return None
    match = (docs[0].get("data") or {}).get("match") or {}
    match_id = match.get("_id")
    if not match_id:
        return None
    teams = match.get("teams") or {}
    h = teams.get("home") or {}
    a = teams.get("away") or {}
    if not h.get("_id") or not a.get("_id"):
        return None
    return {
        "match_id": int(match_id),
        "sport_id": match.get("_sid"),
        "season_id": match.get("_seasonid"),
        "tournament_id": match.get("_utid") or match.get("_tid"),
        "home": {
            "team_id": int(h["_id"]),
            "uid": h.get("uid"),
            "name": h.get("name") or h.get("mediumname") or str(h["_id"]),
            "mediumname": h.get("mediumname") or h.get("name") or str(h["_id"]),
            "abbr": h.get("abbr"),
        },
        "away": {
            "team_id": int(a["_id"]),
            "uid": a.get("uid"),
            "name": a.get("name") or a.get("mediumname") or str(a["_id"]),
            "mediumname": a.get("mediumname") or a.get("name") or str(a["_id"]),
            "abbr": a.get("abbr"),
        },
        "fetched_at": int(time.time()),
    }


def parse_usual_lineup(obj: dict) -> dict | None:
    """Parse Sportradar GISMO stats_team_usuallineup/{team_id}/{season_id} response."""
    docs = obj.get("doc", [])
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    players_raw = data.get("players") or []
    if not players_raw and not data.get("formation"):
        return None

    q = obj.get("queryUrl") or ""
    team_id = None
    season_id = ""
    m = re.search(r"stats_team_usuallineup/(\d+)(?:/(\d+))?", q)
    if m:
        team_id = int(m.group(1))
        season_id = m.group(2) or ""
    if not team_id:
        return None

    players = []
    mins = []
    mvals = []
    sport_num = None
    for p in players_raw:
        if not isinstance(p, dict):
            continue
        ppos = p.get("primaryposition") or {}
        pos_obj = p.get("position") or {}
        if not sport_num and ppos.get("_sportid"):
            sport_num = ppos.get("_sportid")
        mv = p.get("marketvalue")
        mp = p.get("minutesplayed")
        if isinstance(mv, (int, float)) and mv > 0:
            mvals.append(float(mv))
        if isinstance(mp, (int, float)) and mp >= 0:
            mins.append(float(mp))
        players.append({
            "id": p.get("_id"),
            "name": p.get("name") or "",
            "pos": ppos.get("_type") or pos_obj.get("matchpos") or "",
            "role": pos_obj.get("name") or ppos.get("name") or "",
            "shirt": p.get("shirtnumber"),
            "minutes": mp,
            "market_value": mv,
        })

    return {
        "team_id": team_id,
        "season_id": str(season_id),
        "sport_id": f"sr:sport:{int(sport_num)}" if sport_num else "sr:sport:1",
        "formation": data.get("formation") or "",
        "n_starters": len(players),
        "avg_minutes": round(sum(mins) / len(mins), 1) if mins else None,
        "total_market_value": round(sum(mvals), 1) if mvals else None,
        "players": players,
        "fetched_at": int(time.time()),
    }


# ---------------------------------------------------------------------------
# stats_team_lastx
# ---------------------------------------------------------------------------

def _winner(result: dict, home_name: str, team_name: str) -> str:
    """'W', 'D', or 'L' from the perspective of `team_name`."""
    winner = result.get("winner")
    if winner is None:
        return "D"
    is_home = home_name == team_name
    if winner == "home":
        return "W" if is_home else "L"
    if winner == "away":
        return "L" if is_home else "W"
    return "D"


def _ft_goals(match: dict, home_name: str, team_name: str) -> tuple[int, int]:
    """(goals_for, goals_against) from the perspective of `team_name`."""
    ft = match.get("periods", {}).get("ft", {})
    h, a = int(ft.get("home", 0)), int(ft.get("away", 0))
    if home_name == team_name:
        return h, a
    return a, h


def parse_team_lastx(obj: dict) -> dict | None:
    """
    Returns a parsed summary suitable for upsert into `team_form_cache`:
    {
        "team_id": int,          # Sportradar unique team id
        "team_name": str,
        "fetched_at": int,       # unix seconds
        "form_5": float | None,  # 5-match form index (total), latest match
        "form_3": float | None,
        "form_7": float | None,
        "matches": [             # chronological (oldest first), up to 20
            {
                "match_id": int,
                "date_iso": str,
                "home": str,
                "away": str,
                "is_home": bool,
                "gf": int, "ga": int,
                "result": str,     # "W"/"D"/"L"
                "tournament": str,
                "is_friendly": bool,
            }
        ]
    }
    Returns None if the response can't be parsed.
    """
    docs = obj.get("doc", [])
    if not docs:
        return None
    inner = docs[0].get("data", {})
    team_obj = inner.get("team", {})
    team_id = team_obj.get("_id")
    team_name = team_obj.get("name") or team_obj.get("mediumname") or str(team_id)
    if not team_id:
        return None
    raw_sid = team_obj.get("_sid") or ((inner.get("matches") or [{}])[0] or {}).get("_sid")
    sport_id = f"sr:sport:{int(raw_sid)}" if raw_sid else "sr:sport:1"

    tournaments = inner.get("tournaments", {})
    # friendly flags
    friendly_tids = {str(tid) for tid, t in tournaments.items() if t.get("friendly")}

    matches_raw = inner.get("matches", [])
    matches = []
    latest_form = {}

    for m in matches_raw:
        try:
            teams_obj = m.get("teams", {})
            home_name = teams_obj.get("home", {}).get("name", "")
            away_name = teams_obj.get("away", {}).get("name", "")
            is_home = home_name == team_name or teams_obj.get("home", {}).get("uid") == team_id

            tid = str(m.get("_tid", ""))
            is_friendly = tid in friendly_tids

            result_obj = m.get("result", {})
            outcome = _winner(result_obj, home_name if is_home else away_name, team_name)
            gf, ga = _ft_goals(m, home_name if is_home else away_name, team_name)

            # Date from UTS (unix timestamp seconds)
            uts = (m.get("time") or {}).get("uts") or 0
            date_iso = datetime.datetime.fromtimestamp(uts, datetime.timezone.utc).strftime("%Y-%m-%d") if uts else ""

            # Form index from this match (total 5-window is most useful)
            form_entries = m.get("form", [])
            if form_entries:
                form_data = form_entries[0].get("form", {})
                latest_form = form_data  # keep the most recent (first = latest)

            match_tournament = tournaments.get(tid, {}).get("name") or m.get("_tid", "")

            matches.append({
                "match_id": m.get("_id"),
                "date_iso": date_iso,
                "home": home_name,
                "away": away_name,
                "is_home": is_home,
                "gf": gf,
                "ga": ga,
                "result": outcome,
                "tournament": match_tournament,
                "is_friendly": is_friendly,
            })
        except (KeyError, TypeError, ValueError):
            continue

    # Form indices: use the latest match's form entry (most recent performance index)
    def _fi(window: str) -> float | None:
        v = latest_form.get("total", {}).get(window)
        if v is not None:
            try:
                return round(float(v), 6)
            except (TypeError, ValueError):
                pass
        return None

    return {
        "team_id": team_id,
        "team_name": team_name,
        "sport_id": sport_id,
        "fetched_at": int(time.time()),
        "form_3": _fi("3"),
        "form_5": _fi("5"),
        "form_7": _fi("7"),
        "matches": list(reversed(matches)),  # oldest first
    }


# ---------------------------------------------------------------------------
# H2H (stats_versus_recent)
# ---------------------------------------------------------------------------

def parse_h2h(obj: dict) -> dict | None:
    """
    Returns {
        "team1_id": int, "team2_id": int, "fetched_at": int,
        "matches": [...same schema as parse_team_lastx...]
    }
    or None.
    """
    docs = obj.get("doc", [])
    if not docs:
        return None
    inner = docs[0].get("data", {})
    matches_raw = inner.get("matches", [])
    if not matches_raw:
        return None

    team1_id = obj.get("queryUrl", "").split("/")[-2] if "/" in obj.get("queryUrl", "") else None
    team2_id = obj.get("queryUrl", "").split("/")[-1] if "/" in obj.get("queryUrl", "") else None

    matches = []
    for m in matches_raw:
        try:
            teams_obj = m.get("teams", {})
            home_name = teams_obj.get("home", {}).get("name", "")
            away_name = teams_obj.get("away", {}).get("name", "")
            ft = m.get("periods", {}).get("ft", {})
            uts = (m.get("time") or {}).get("uts") or 0
            date_iso = datetime.datetime.fromtimestamp(uts, datetime.timezone.utc).strftime("%Y-%m-%d") if uts else ""
            winner = m.get("result", {}).get("winner")
            matches.append({
                "match_id": m.get("_id"),
                "date_iso": date_iso,
                "home": home_name,
                "away": away_name,
                "home_goals": int(ft.get("home", 0)),
                "away_goals": int(ft.get("away", 0)),
                "winner": winner,  # "home"/"away"/None
            })
        except (KeyError, TypeError, ValueError):
            continue

    raw_sid = (matches_raw[0] or {}).get("_sid") if matches_raw else None
    sport_id = f"sr:sport:{int(raw_sid)}" if raw_sid else "sr:sport:1"
    return {
        "team1_id": team1_id,
        "team2_id": team2_id,
        "sport_id": sport_id,
        "fetched_at": int(time.time()),
        "matches": list(reversed(matches)),
    }


# ---------------------------------------------------------------------------
# Standings (stats_season_standings)
# ---------------------------------------------------------------------------

def parse_standings(obj: dict) -> list[dict] | None:
    """
    Returns a list of row dicts for league_standings upsert, or None.
    Each row: {tournament_id, team_name, pos, played, won, drawn, lost, gf, ga, gd, points, fetched_at}
    """
    docs = obj.get("doc", [])
    if not docs:
        return None
    inner = docs[0].get("data", {})
    # Sportradar standings can nest under "tables" or "standings"
    tables = inner.get("tables") or inner.get("standings") or []
    if not tables and inner.get("rows"):
        tables = [inner]

    tid = ""
    q = obj.get("queryUrl", "")
    if q:
        tid = q.strip("/").split("/")[-1]

    rows_out = []
    fetched = int(time.time())
    for table in tables:
        rows = table.get("rows") or table.get("tablerows") or []
        for row in rows:
            team = row.get("team") or row.get("uniqueteam") or {}
            tname = team.get("name") or team.get("mediumname") or ""
            if not tname:
                continue
            rows_out.append({
                "tournament_id": tid,
                "team_name": tname,
                "pos": int(row.get("pos") or row.get("rank") or 0),
                "played": int(row.get("total") if row.get("total") is not None else (row.get("played") or row.get("total_played") or 0)),
                "won": int(row.get("winTotal") if row.get("winTotal") is not None else (row.get("won") or row.get("total_won") or 0)),
                "drawn": int(row.get("drawTotal") if row.get("drawTotal") is not None else (row.get("drawn") or row.get("total_drawn") or 0)),
                "lost": int(row.get("lossTotal") if row.get("lossTotal") is not None else (row.get("lost") or row.get("total_lost") or 0)),
                "gf": int(row.get("goalsForTotal") if row.get("goalsForTotal") is not None else (row.get("goals_for") or row.get("goalsscored") or 0)),
                "ga": int(row.get("goalsAgainstTotal") if row.get("goalsAgainstTotal") is not None else (row.get("goals_against") or row.get("goalsreceived") or 0)),
                "gd": int(row.get("goalDiffTotal") if row.get("goalDiffTotal") is not None else (row.get("goal_diff") or row.get("goaldiff") or 0)),
                "points": int(row.get("pointsTotal") if row.get("pointsTotal") is not None else (row.get("points") or 0)),
                "pos_home": row.get("posHome"),
                "pos_away": row.get("posAway"),
                "played_home": row.get("home"),
                "played_away": row.get("away"),
                "gf_home": row.get("goalsForHome"),
                "ga_home": row.get("goalsAgainstHome"),
                "gf_away": row.get("goalsForAway"),
                "ga_away": row.get("goalsAgainstAway"),
                "points_home": row.get("pointsHome"),
                "points_away": row.get("pointsAway"),
                "fetched_at": fetched,
            })
    return rows_out or None
