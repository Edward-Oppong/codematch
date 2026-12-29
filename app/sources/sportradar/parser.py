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

def _d(x):
    """x when it is a dict, else an empty dict: SportRadar sends [] where a dict is usual when there is nothing."""
    return x if isinstance(x, dict) else {}


def _docs(obj):
    """The 'doc' list of a response, as a list of dicts. A single dict is wrapped; anything odd gives []."""
    docs = _d(obj).get("doc", [])
    if isinstance(docs, dict):
        docs = [docs]
    return [x for x in docs if isinstance(x, dict)] if isinstance(docs, list) else []


def classify(obj: dict) -> str | None:
    """Return 'team_lastx', 'h2h', 'standings', or None."""
    if not isinstance(obj, dict):
        return None
    # GISMO wraps in {"queryUrl": ..., "doc": [...]}
    q = obj.get("queryUrl", "")
    if isinstance(q, str):
        for prefix, kind in (
            ("stats_match_stats", "match_stats"),
            ("stats_team_usuallineup", "usual_lineup"),
            ("stats_team_lastx", "team_lastx"),
            ("stats_versus_recent", "h2h"),
            ("stats_team_versusrecent", "h2h"),
            ("stats_season_standings", "standings"),
            ("season_livetable", "standings"),
            ("stats_season_tables", "standings"),
            ("stats_season_uniqueteamstats", "season_uniqueteamstats"),
            ("stats_season_overunder", "season_overunder"),
            ("stats_season_fixtures", "season_fixtures"),
            ("stats_season_topgoals", "season_topgoals"),
            ("stats_season_teamdisciplinary", "team_disciplinary"),
            ("stats_season_teamscoringconceding", "team_scoringconceding"),
            ("match_info", "match_info"),
            ("match_funfacts", "match_funfacts"),
            ("match_squads", "match_squads"),
            ("match_detailsextended", "match_detailsextended"),
            ("match_timeline", "match_timeline"),
            ("stats_match_situation", "match_situation"),
        ):
            if q.startswith(prefix):
                return kind
    # Also accept unwrapped doc array elements
    docs = _docs(obj)
    if docs and isinstance(docs, list):
        event = (docs[0] or {}).get("event", "")
        for key, kind in (
            ("stats_match_stats", "match_stats"),
            ("stats_team_usuallineup", "usual_lineup"),
            ("stats_team_lastx", "team_lastx"),
            ("stats_versus_recent", "h2h"),
            ("stats_team_versusrecent", "h2h"),
            ("stats_season_standings", "standings"),
            ("season_livetable", "standings"),
            ("stats_season_tables", "standings"),
            ("stats_season_uniqueteamstats", "season_uniqueteamstats"),
            ("stats_season_overunder", "season_overunder"),
            ("stats_season_fixtures", "season_fixtures"),
            ("stats_season_topgoals", "season_topgoals"),
            ("stats_season_teamdisciplinary", "team_disciplinary"),
            ("stats_season_teamscoringconceding", "team_scoringconceding"),
            ("match_info", "match_info"),
            ("match_funfacts", "match_funfacts"),
            ("match_squads", "match_squads"),
            ("match_detailsextended", "match_detailsextended"),
            ("match_timeline", "match_timeline"),
            ("stats_match_situation", "match_situation"),
            ("standing", "standings"),
        ):
            if key in event:
                return kind
    return None


def _team_number(team: dict) -> int | None:
    """The number Sportradar's team pages use. A match names each team twice: `uid` is the club, and it is also the number
    in SportyBet's own team id (sr:competitor:3425). `_id` is another list, where the same number is some other team: asked
    with it, LA Clippers came back as a tennis pair and Memphis as Croatia's under 20 side."""
    n = team.get("uid") or team.get("_id")
    try:
        return int(n)
    except (TypeError, ValueError):
        return None


def parse_match_stats(obj: dict) -> dict | None:
    """Parse Sportradar GISMO stats_match_stats/{match_id} metadata (team IDs, names, season ID)."""
    docs = _docs(obj)
    if not docs:
        return None
    data = _d(docs[0].get("data"))
    match = _d(data.get("match")) or data              # some answers hold the teams straight under data
    match_id = match.get("_id")
    if not match_id:                                    # the address ends with the match number
        tail = str(_d(obj).get("queryUrl") or "").rstrip("/").split("/")[-1]
        match_id = tail if tail.isdigit() else None
    if not match_id:
        return None
    teams = _d(match.get("teams"))
    h = _d(teams.get("home"))
    a = _d(teams.get("away"))
    hid, aid = _team_number(h), _team_number(a)
    if not hid or not aid:
        return None
    return {
        "match_id": int(match_id),
        "sport_id": match.get("_sid"),
        "season_id": match.get("_seasonid"),
        "tournament_id": match.get("_utid") or match.get("_tid"),
        "home": {
            "team_id": hid,
            "uid": h.get("uid"),
            "name": h.get("name") or h.get("mediumname") or str(hid),
            "mediumname": h.get("mediumname") or h.get("name") or str(hid),
            "abbr": h.get("abbr"),
        },
        "away": {
            "team_id": aid,
            "uid": a.get("uid"),
            "name": a.get("name") or a.get("mediumname") or str(aid),
            "mediumname": a.get("mediumname") or a.get("name") or str(aid),
            "abbr": a.get("abbr"),
        },
        "fetched_at": int(time.time()),
    }


def parse_usual_lineup(obj: dict) -> dict | None:
    """Parse Sportradar GISMO stats_team_usuallineup/{team_id}/{season_id} response."""
    docs = _docs(obj)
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

def _winner(result: dict, is_home: bool) -> str:
    """'W', 'D', or 'L' for the home side or the away side."""
    winner = result.get("winner")
    if winner is None:
        return "D"
    if winner == "home":
        return "W" if is_home else "L"
    if winner == "away":
        return "L" if is_home else "W"
    return "D"


def _ft_goals(match: dict, is_home: bool) -> tuple[int, int]:
    """(scored, conceded) for the home side or the away side. A match with no full time score raises KeyError and is left
    out, so a postponed game never counts as 0:0. Basketball counts overtime, as its main markets do."""
    ft = match["periods"]["ft"]
    if match.get("_sid") == 2 and match["periods"].get("ot"):
        ft = match["periods"]["ot"]
    h, a = int(ft["home"]), int(ft["away"])
    return (h, a) if is_home else (a, h)


def _periods(m: dict, is_home: bool) -> dict:
    """{'p1': [scored, conceded], ...} of one match from this team's side, halves in football and quarters in basketball."""
    out = {}
    for k, v in _d(m.get("periods")).items():
        h, a = _d(v).get("home"), _d(v).get("away")
        if re.fullmatch(r"p\d", str(k)) and isinstance(h, int) and isinstance(a, int):
            out[k] = [h, a] if is_home else [a, h]
    return out


def parse_season_fixtures(obj: dict) -> dict | None:
    """Every finished match of a season: {season_id, sport_id, matches: [(time, home id, away id, home score, away score)]}."""
    docs = _docs(obj)
    data = _d(docs[0].get("data")) if docs else {}
    got = data.get("matches")
    got = list(got.values()) if isinstance(got, dict) else got if isinstance(got, list) else []
    out, log, sid, sport = [], [], None, None
    tail = re.search(r"stats_season_fixtures/(\d+)", str(obj.get("queryUrl") or ""))
    for m in got:
        m = _d(m)
        teams, res = _d(m.get("teams")), _d(m.get("result"))
        h, a = _team_number(_d(teams.get("home"))), _team_number(_d(teams.get("away")))
        sid, sport = sid or m.get("_seasonid"), sport or m.get("_sid")
        if h and a and isinstance(res.get("home"), int) and isinstance(res.get("away"), int):
            at, p1 = _d(m.get("time")).get("uts") or 0, _d(_d(m.get("periods")).get("p1"))
            out.append((at, h, a, res["home"], res["away"]))
            half = (p1["home"], p1["away"]) if isinstance(p1.get("home"), int) and isinstance(p1.get("away"), int) else None
            ft = _d(_d(m.get("periods")).get("ft"))              # after extra time the result is not the score bets are settled on
            if sport == 1 and str(m.get("_id") or "").isdigit():
                score = (ft["home"], ft["away"]) if isinstance(ft.get("home"), int) and isinstance(ft.get("away"), int) else (res["home"], res["away"])
                log.append({"id": int(m["_id"]), "at": at, "home": h, "away": a, "score": score, "half": half, "comment": m.get("comment") or ""})
    sid = tail.group(1) if tail else sid
    return {"season_id": str(sid), "sport_id": f"sr:sport:{int(sport or 1)}", "matches": out, "log": log} if sid and out else None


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
    docs = _docs(obj)
    if not docs:
        return None
    inner = _d(docs[0].get("data"))
    team_obj = _d(inner.get("team"))
    team_id = team_obj.get("_id")
    team_name = team_obj.get("name") or team_obj.get("mediumname") or str(team_id)
    if not team_id:
        return None
    raw_sid = team_obj.get("_sid") or ((inner.get("matches") or [{}])[0] or {}).get("_sid")
    sport_id = f"sr:sport:{int(raw_sid)}" if raw_sid else "sr:sport:1"

    tournaments = _d(inner.get("tournaments"))
    # friendly flags
    friendly_tids = {str(tid) for tid, t in tournaments.items() if _d(t).get("friendly")}

    matches_raw = [m for m in (inner.get("matches") or []) if isinstance(m, dict)]
    matches = []
    latest_form = {}

    for m in matches_raw:
        try:
            teams_obj = _d(m.get("teams"))
            home_name = _d(teams_obj.get("home")).get("name", "")
            away_name = _d(teams_obj.get("away")).get("name", "")
            home_uid = _d(teams_obj.get("home")).get("uid")
            is_home = home_uid == team_id if home_uid else home_name == team_name

            tid = str(m.get("_tid", ""))
            is_friendly = tid in friendly_tids

            result_obj = _d(m.get("result"))
            outcome = _winner(result_obj, is_home)
            gf, ga = _ft_goals(m, is_home)

            # Date from UTS (unix timestamp seconds)
            uts = (m.get("time") or {}).get("uts") or 0
            date_iso = datetime.datetime.fromtimestamp(uts, datetime.timezone.utc).strftime("%Y-%m-%d") if uts else ""

            # Form index from this match (total 5-window is most useful)
            form_entries = m.get("form") or []
            if isinstance(form_entries, list) and form_entries and isinstance(form_entries[0], dict):
                latest_form = _d(form_entries[0].get("form"))  # keep the most recent (first = latest)

            match_tournament = _d(tournaments.get(tid)).get("name") or m.get("_tid", "")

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
                "periods": _periods(m, is_home),
            })
        except (KeyError, TypeError, ValueError, AttributeError):
            continue

    # Form indices: use the latest match's form entry (most recent performance index)
    def _fi(window: str) -> float | None:
        v = _d(latest_form.get("total")).get(window)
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
    docs = _docs(obj)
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
            ft = m["periods"]["ft"]
            uts = (m.get("time") or {}).get("uts") or 0
            date_iso = datetime.datetime.fromtimestamp(uts, datetime.timezone.utc).strftime("%Y-%m-%d") if uts else ""
            winner = m.get("result", {}).get("winner")
            matches.append({
                "match_id": m.get("_id"),
                "date_iso": date_iso,
                "home": home_name,
                "away": away_name,
                "home_goals": int(ft["home"]),
                "away_goals": int(ft["away"]),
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
    docs = _docs(obj)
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

    rows_out, seen = [], set()
    basketball = inner.get("_sid") == 2
    fetched = int(time.time())
    for table in tables:
        rows = table.get("rows") or table.get("tablerows") or []
        for row in rows:
            team = row.get("team") or row.get("uniqueteam") or {}
            tname = team.get("name") or team.get("mediumname") or ""
            if not tname:
                continue
            if basketball and tname in seen:        # the NBA sends the league first, then each conference and division
                continue
            seen.add(tname)
            rows_out.append({
                "tournament_id": tid,
                "team_name": tname,
                "pos": int(row.get("pos") or row.get("rank") or 0),
                "played": int(row.get("total") if row.get("total") is not None else (row.get("played") or row.get("total_played") or 0)),
                "won": int(row.get("winTotal") if row.get("winTotal") is not None else (row.get("won") or row.get("total_won") or 0)),
                "drawn": int(row.get("drawTotal") if row.get("drawTotal") is not None else (row.get("drawn") or row.get("total_drawn") or 0)),
                "lost": int(row.get("lossTotal") if row.get("lossTotal") is not None else (row.get("lost") or row.get("total_lost") or 0)),
                **({"no_goals": True} if basketball and row.get("goalsForTotal") is None else {}),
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
    for r in rows_out:
        if r.pop("no_goals", False):                # wins and losses only: an unknown difference is not a difference of 0
            r["gf"] = r["ga"] = r["gd"] = r["points"] = None
    return rows_out or None


# ---------------------------------------------------------------------------
# Phase A: Season Stats, O/U, Top Scorers, Discipline, Scoring, Info, Squads
# ---------------------------------------------------------------------------

def _q_ids(obj: dict, endpoint: str) -> list[str]:
    q = obj.get("queryUrl") or ""
    if endpoint in q:
        tail = q.split(endpoint, 1)[1].strip("/").split("?")[0]
        return [x for x in tail.split("/") if x]
    return []


def _num_val(node, default=None):
    if isinstance(node, (int, float)):
        return float(node)
    if isinstance(node, str):
        try:
            return float(node)
        except ValueError:
            return default
    return default


def parse_season_uniqueteamstats(obj: dict) -> dict | None:
    """Parse stats_season_uniqueteamstats/{season_id} for league-wide corners, cards, shots & possession."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    uteams = ((data.get("stats") or {}).get("uniqueteams")) or {}
    if not isinstance(uteams, dict) or not uteams:
        return None
    parts = _q_ids(obj, "stats_season_uniqueteamstats")
    season_id = parts[0] if parts else str(data.get("seasonid") or "")
    teams = []
    sport = _d(data.get("season")).get("_sid") or 1
    for k, row in uteams.items():
        if not isinstance(row, dict):
            continue
        ut = row.get("uniqueteam") or {}
        tid = ut.get("_id") or (int(k) if str(k).isdigit() else None)
        if not tid:
            continue
        def _avg(field):
            node = row.get(field)
            return _num_val(node.get("average") if isinstance(node, dict) else None)
        def _tot(field):
            node = row.get(field)
            return _num_val(node.get("total") if isinstance(node, dict) else None)
        teams.append({
            "team_id": int(tid),
            "team_name": ut.get("name") or ut.get("mediumname") or str(tid),
            "abbr": ut.get("abbr") or "",
            "matches": int(_tot("matches") or 0),
            "corner_kicks_avg": _avg("corner_kicks"),
            "yellow_cards_avg": _avg("yellow_cards"),
            "red_cards_avg": _avg("red_cards"),
            "yellowred_cards_avg": _avg("yellowred_cards"),
            "cards_given_avg": _avg("cards_given"),
            "shots_on_goal_avg": _avg("shots_on_goal"),
            "shots_off_goal_avg": _avg("shots_off_goal"),
            "shots_blocked_avg": _avg("shots_blocked"),
            "ball_possession_avg": _avg("ball_possession"),
            "freekicks_avg": _avg("freekicks"),
            "offside_avg": _avg("offside"),
            "goals_scored_avg": _avg("goals_scored"),
            "goals_conceded_avg": _avg("goals_conceded"),
            "clean_sheets": int(_tot("clean_sheet") or 0),
            "points_scored_avg": _avg("points_scored"),             # basketball
            "points_allowed_avg": _avg("opponent_points_per_game"),
        })
    if not teams:
        return None
    return {"season_id": str(season_id), "sport_id": f"sr:sport:{sport}", "fetched_at": int(time.time()), "teams": teams}


def parse_season_overunder(obj: dict) -> dict | None:
    """Parse stats_season_overunder/{season_id} for FT/1H/2H Over/Under & half win rates per team."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    stats = data.get("stats") or {}
    if not isinstance(stats, dict) or not stats:
        return None
    parts = _q_ids(obj, "stats_season_overunder")
    season_id = parts[0] if parts else ""
    teams = {}
    for k, v in stats.items():
        if str(k).isdigit() and isinstance(v, dict):
            teams[int(k)] = v
    return {"season_id": str(season_id), "fetched_at": int(time.time()), "teams": teams} if teams else None


def parse_season_topgoals(obj: dict) -> dict | None:
    """Parse stats_season_topgoals/{season_id} grouped by unique team ID."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    players = data.get("players") or []
    if not players:
        return None
    parts = _q_ids(obj, "stats_season_topgoals")
    season_id = parts[0] if parts else ""
    by_team: dict[str, list[dict]] = {}
    for item in players:
        p = item.get("player") or {}
        tmap = item.get("teams") or {}
        for tid, ts in tmap.items():
            if not isinstance(ts, dict):
                continue
            by_team.setdefault(str(tid), []).append({
                "id": p.get("_id"),
                "name": p.get("name") or "",
                "position": p.get("position") or "",
                "goals": int(_num_val(ts.get("goals"), 0) or 0),
                "penalties": int(_num_val(ts.get("penalties"), 0) or 0),
                "matches": int(_num_val(ts.get("matches"), 0) or 0),
                "minutes_played": int(_num_val(ts.get("minutes_played"), 0) or 0),
                "first_goals": int(_num_val(ts.get("first_goals"), 0) or 0),
            })
    for tid in by_team:
        by_team[tid].sort(key=lambda x: (-x["goals"], -x["minutes_played"]))
        by_team[tid] = by_team[tid][:8]
    return {"season_id": str(season_id), "fetched_at": int(time.time()), "by_team": by_team} if by_team else None


def parse_team_disciplinary(obj: dict) -> dict | None:
    """Parse stats_season_teamdisciplinary/{season_id}/{uid} (Home vs Away cards & penalties)."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    stats = data.get("stats") or {}
    if not stats:
        return None
    parts = _q_ids(obj, "stats_season_teamdisciplinary")
    season_id = parts[0] if len(parts) >= 1 else ""
    team_id = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    if not team_id:
        return None
    def _split(key):
        node = stats.get(key) or {}
        return {"total": _num_val(node.get("total")), "home": _num_val(node.get("home")), "away": _num_val(node.get("away"))}
    return {
        "season_id": str(season_id),
        "team_id": team_id,
        "fetched_at": int(time.time()),
        "stats": {
            "matches": _split("totalmatches"),
            "yellow_avg": _split("yellowcardsaverage"),
            "red_avg": _split("redcardsaverage"),
            "yellowred_avg": _split("yellowredcardsaverage"),
            "pen_against_avg": _split("penaltiesawardedagainstaverage"),
        },
    }


def parse_team_scoringconceding(obj: dict) -> dict | None:
    """Parse stats_season_teamscoringconceding/{season_id}/{uid}/-1."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    stats = data.get("stats") or {}
    if not stats:
        return None
    parts = _q_ids(obj, "stats_season_teamscoringconceding")
    season_id = parts[0] if len(parts) >= 1 else ""
    team_id = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    if not team_id:
        return None
    return {
        "season_id": str(season_id),
        "team_id": team_id,
        "fetched_at": int(time.time()),
        "stats": {
            "scoring": stats.get("scoring") or {},
            "conceding": stats.get("conceding") or {},
        },
    }


def covers(obj: dict) -> dict:
    """What Sportradar says it holds for this match's league (statscoverage), so the rest is not asked for."""
    data = _d((_docs(obj) or [{}])[0].get("data"))
    cov = _d(_d(data.get("match")).get("statscoverage")) or _d(data.get("statscoverage"))
    return {k: bool(cov[k]) for k in ("lineups", "disciplinary", "topgoals", "overunder", "leaguetable", "headtohead") if k in cov}


def parse_match_info(obj: dict) -> dict | None:
    """Parse match_info/{match_id} for referee, managers, stadium, and coverage flags."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    m = data.get("match") or {}
    parts = _q_ids(obj, "match_info")
    mid = m.get("_id") or (int(parts[0]) if parts and parts[0].isdigit() else None)
    if not mid:
        return None
    ref = data.get("referee") or {}
    mgr = data.get("manager") or {}
    stad = data.get("stadium") or {}
    return {
        "match_id": int(mid),
        "fetched_at": int(time.time()),
        "referee": {
            "id": ref.get("_id"),
            "name": ref.get("fullname") or ref.get("name") or "",
            "country": (ref.get("nationality") or {}).get("name") or "",
        },
        "managers": {
            "home": ((mgr.get("home") or {}).get("name") or ""),
            "away": ((mgr.get("away") or {}).get("name") or ""),
        },
        "stadium": stad.get("name") or "",
        "coverage": m.get("coverage") or {},
        "cards": m.get("cards") or {},
    }


def parse_match_funfacts(obj: dict) -> dict | None:
    """Parse match_funfacts/{match_id} for automated trend strings."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    parts = _q_ids(obj, "match_funfacts")
    mid = int(parts[0]) if parts and parts[0].isdigit() else None
    if not mid:
        return None
    facts = [str(f) for f in (data.get("funfacts") or []) if f]
    if not facts:
        facts = [str(f.get("sentence")) for f in (data.get("facts") or []) if isinstance(f, dict) and f.get("sentence")]
    return {"match_id": mid, "facts": facts[:12], "fetched_at": int(time.time())}


def parse_match_squads(obj: dict) -> dict | None:
    """Parse match_squads/{match_id} for confirmed starting XI & substitutes."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    parts = _q_ids(obj, "match_squads")
    mid = (data.get("match") or {}).get("_id") or (int(parts[0]) if parts and parts[0].isdigit() else None)
    if not mid:
        return None
    players_map = data.get("players") or {}

    def _side(key):
        s = data.get(key) or {}
        starters = []
        for item in (s.get("startinglineup") or []):
            pid = item.get("playerid") or item.get("_id") or (item if isinstance(item, (int, str)) else None)
            pinfo = (players_map.get(str(pid)) or {}) if pid is not None else {}
            name = (item.get("playername") or item.get("name") or pinfo.get("name") or "") if isinstance(item, dict) else (pinfo.get("name") or str(item))
            starters.append({"id": pid, "name": name})
        subs = []
        for item in (s.get("substitutes") or []):
            pid = item.get("playerid") or item.get("_id") or (item if isinstance(item, (int, str)) else None)
            pinfo = (players_map.get(str(pid)) or {}) if pid is not None else {}
            name = (item.get("playername") or item.get("name") or pinfo.get("name") or "") if isinstance(item, dict) else (pinfo.get("name") or str(item))
            subs.append({"id": pid, "name": name})
        return starters, subs

    h_st, h_sub = _side("home")
    a_st, a_sub = _side("away")
    return {
        "match_id": int(mid),
        "fetched_at": int(time.time()),
        "home_starters": h_st,
        "away_starters": a_st,
        "home_subs": h_sub,
        "away_subs": a_sub,
    }


# ---------------------------------------------------------------------------
# Phase B: Live In-Play Telemetry (detailsextended, timeline, situation)
# ---------------------------------------------------------------------------

_LIVE_VAL_MAP = {
    "124": "corners",
    "40": "yellow_cards",
    "45": "yellowred_cards",
    "50": "red_cards",
    "125": "shots_on",
    "126": "shots_off",
    "171": "shots_blocked",
    "129": "fouls",
    "120": "freekicks",
    "127": "saves",
    "123": "offsides",
    "161": "penalties",
    "1126": "attack_pct",
    "1029": "dangerous_pct",
    "1030": "safe_pct",
}


def parse_match_detailsextended(obj: dict) -> dict | None:
    """Parse match_detailsextended/{match_id} live stats (corners, cards, shots, attacks)."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    parts = _q_ids(obj, "match_detailsextended")
    mid = int(parts[0]) if parts and parts[0].isdigit() else None
    if not mid or not isinstance(data, dict):
        return None
    values = data.get("values") or {}
    if not isinstance(values, dict) or not values:
        return None
    parsed: dict[str, dict[str, float]] = {}
    for code, field in _LIVE_VAL_MAP.items():
        node = values.get(code)
        if isinstance(node, dict):
            val = node.get("value") if isinstance(node.get("value"), dict) else node
            h = _num_val(val.get("home"))
            a = _num_val(val.get("away"))
            if h is not None and a is not None:
                parsed[field] = {"home": h, "away": a}
    return {"match_id": mid, "fetched_at": int(time.time()), "stats": parsed} if parsed else None


def parse_match_timeline(obj: dict) -> dict | None:
    """Parse match_timeline/{match_id} for live events (corners, cards, goals, shots)."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    parts = _q_ids(obj, "match_timeline")
    mid = (data.get("match") or {}).get("_id") or (int(parts[0]) if parts and parts[0].isdigit() else None)
    if not mid:
        return None
    raw_evs = data.get("events") or []
    evs = []
    for e in raw_evs[-40:]:
        if not isinstance(e, dict):
            continue
        t = (e.get("type") or "").lower()
        if t in ("goal", "card", "corner", "penalty", "substitution", "shotofftarget", "shotontarget"):
            evs.append({
                "id": e.get("_id"),
                "type": t,
                "name": e.get("name") or t,
                "time": e.get("time"),
                "team": e.get("team") or "",
                "card": e.get("card"),
                "player": (e.get("player") or {}).get("name") if isinstance(e.get("player"), dict) else (e.get("playername") or ""),
            })
    m = data.get("match") or {}
    return {
        "match_id": int(mid),
        "fetched_at": int(time.time()),
        "status": ((m.get("status") or {}).get("name") or ""),
        "time_min": ((m.get("timeinfo") or {}).get("played") or (evs[-1]["time"] if evs else None)),
        "events": evs,
    }


def parse_match_situation(obj: dict) -> dict | None:
    """Parse stats_match_situation/{match_id} for recent attack/dangerous pressure."""
    docs = _docs(obj)
    if not docs:
        return None
    data = (docs[0] or {}).get("data") or {}
    parts = _q_ids(obj, "stats_match_situation")
    mid = int(parts[0]) if parts and parts[0].isdigit() else None
    arr = data.get("data") or []
    if not mid or not arr:
        return None
    tail = [x for x in arr[-15:] if isinstance(x, dict)]
    h_att = sum(_num_val((x.get("home") or {}).get("attackcount"), 0) or 0 for x in tail)
    a_att = sum(_num_val((x.get("away") or {}).get("attackcount"), 0) or 0 for x in tail)
    h_dang = sum(_num_val((x.get("home") or {}).get("dangerouscount"), 0) or 0 for x in tail)
    a_dang = sum(_num_val((x.get("away") or {}).get("dangerouscount"), 0) or 0 for x in tail)
    last_min = tail[-1].get("time") if tail else None
    return {
        "match_id": mid,
        "fetched_at": int(time.time()),
        "last_min": last_min,
        "recent_15m": {
            "home_attack": int(h_att),
            "away_attack": int(a_att),
            "home_dangerous": int(h_dang),
            "away_dangerous": int(a_dang),
        },
    }
