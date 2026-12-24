"""Historical Basketball Data Importer (ESPN Basketball API, CSV, and settled SportyBet events)."""
from __future__ import annotations

import csv
import datetime
import io
import json
import urllib.request

from ...analysis.features import normalize_team

BB_LEAGUES = {
    "NBA": ("nba", "USA NBA"),
    "WNBA": ("wnba", "USA WNBA"),
    "NCAAM": ("mens-college-basketball", "USA NCAA Men"),
    "NCAAW": ("womens-college-basketball", "USA NCAA Women"),
    "EURO": (None, "Euroleague"),
    "ECUP": (None, "Eurocup"),
    "ACB": (None, "Spain Liga ACB"),
    "BBL": (None, "Germany BBL"),
    "ITA": (None, "Italy Serie A"),
    "TUR": (None, "Turkiye Super Lig"),
    "GRE": (None, "Greece Basketball League"),
    "FRA": (None, "France LNB Elite"),
    "NBL": (None, "Australia NBL"),
}

TOURNAMENT_TO_BB_LEAGUE = {
    "sr:tournament:132": "NBA",
    "sr:tournament:486": "WNBA",
    "sr:tournament:648": "NCAAM",
    "sr:tournament:28370": "NCAAM",
    "sr:tournament:33946": "NCAAW",
    "sr:tournament:138": "EURO",
    "sr:tournament:141": "ECUP",
    "sr:tournament:264": "ACB",
    "sr:tournament:227": "BBL",
    "sr:tournament:262": "ITA",
    "sr:tournament:519": "TUR",
    "sr:tournament:304": "GRE",
    "sr:tournament:156": "FRA",
    "sr:tournament:1524": "NBL",
}

SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/{slug}/scoreboard?dates={yyyymmdd}"
INJURIES_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/{slug}/injuries"


def parse_espn_injuries(data: dict, con=None) -> dict[str, list[str]]:
    """Parse ESPN basketball injuries JSON into {canonical_team: ['Player (Out)', ...]}."""
    out: dict[str, list[str]] = {}
    for team_entry in data.get("injuries") or []:
        tname = (team_entry.get("displayName") or (team_entry.get("team") or {}).get("displayName") or "").strip()
        if not tname:
            continue
        canon = normalize_team(tname, con, sport_id="sr:sport:2") if con is not None else tname
        flagged = []
        for inj in team_entry.get("injuries") or []:
            st = (inj.get("status") or "").strip()
            if st.lower() in ("out", "doubtful", "day-to-day", "questionable", "suspension", "suspended"):
                athlete = (inj.get("athlete") or {}).get("displayName") or (inj.get("athlete") or {}).get("shortName") or ""
                if athlete:
                    flagged.append(f"{athlete} ({st})")
        if flagged:
            out[canon] = flagged[:5]
    return out


def fetch_injuries(con, league_code: str = "NBA") -> dict[str, list[str]]:
    """Fetch and cache ESPN injury report for a supported basketball league."""
    from ... import store
    entry = BB_LEAGUES.get(league_code)
    if not entry or not entry[0]:
        return {}
    url = INJURIES_URL.format(slug=entry[0])
    req = urllib.request.Request(url, headers={"User-Agent": "CodeMatch/3.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parsed = parse_espn_injuries(data, con=con)
    store.put_blob(con, f"bb_injuries:{league_code}", "meta", parsed, n=len(parsed), name=f"{league_code} injuries")
    return parsed


def injuries_for_league(con, league_code: str) -> dict[str, list[str]]:
    """Return cached injuries if fresh (< 12h), else {}."""
    import time as _time
    from ... import store
    r = store.get_blob(con, f"bb_injuries:{league_code}")
    if not r:
        return {}
    data, saved_at, _ = r
    if saved_at and (_time.time() - saved_at) > 43200:
        return {}
    return data if isinstance(data, dict) else {}


def _int_or_none(v):
    if v in (None, "", "NA", "null"):
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _float_or_none(v):
    if v in (None, "", "NA", "null"):
        return None
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def _american_to_decimal(ml) -> float | None:
    if isinstance(ml, str) and ml.strip().upper() in ("EVEN", "EV", "PK", "PICK"):
        return 2.0
    val = _float_or_none(ml)
    if val is None or val == 0:
        return None
    if 1.01 <= val < 100.0:
        return round(val, 3)
    if val >= 100:
        return round(1.0 + (val / 100.0), 3)
    if val <= -100:
        return round(1.0 + (100.0 / abs(val)), 3)
    return None


def _stat_int(stats_list: list[dict], *names: str) -> int | None:
    for s in stats_list or []:
        if s.get("name") in names:
            val = s.get("displayValue") or ""
            if "-" in str(val):
                # e.g. fieldGoalsMade-fieldGoalsAttempted "35-80" -> take attempted
                parts = str(val).split("-")
                if len(parts) == 2:
                    return _int_or_none(parts[1])
            return _int_or_none(val)
    return None


def _season_for_date(d: datetime.date) -> str:
    y = d.year if d.month >= 9 else d.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def parse_espn_scoreboard(data: dict, league_code: str, season: str) -> list[dict]:
    """Parse ESPN basketball scoreboard JSON into `historical_bb_matches` rows."""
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
        h_pts = _int_or_none(home_c.get("score"))
        a_pts = _int_or_none(away_c.get("score"))
        if h_pts is None or a_pts is None:
            continue
        raw_date = (ev.get("date") or comp.get("date") or "")[:10]
        if len(raw_date) != 10:
            continue

        h_ls = [_int_or_none(x.get("value")) for x in (home_c.get("linescores") or [])]
        a_ls = [_int_or_none(x.get("value")) for x in (away_c.get("linescores") or [])]
        went_ot = 1 if len(h_ls) > 4 or len(a_ls) > 4 else 0

        # Parse odds if ESPN attaches them
        odds_h = odds_a = spread_line = total_line = None
        odds_list = comp.get("odds") or []
        if odds_list and isinstance(odds_list[0], dict):
            o0 = odds_list[0]
            total_line = _float_or_none(o0.get("overUnder"))
            sp = _float_or_none(o0.get("spread"))
            if sp is not None:
                spread_line = sp
            ho = (o0.get("homeTeamOdds") or {})
            ao = (o0.get("awayTeamOdds") or {})
            odds_h = _american_to_decimal(ho.get("moneyLine"))
            odds_a = _american_to_decimal(ao.get("moneyLine"))

        h_stats = home_c.get("statistics") or []
        a_stats = away_c.get("statistics") or []
        rows.append({
            "source": "espn",
            "league_code": league_code,
            "season": season,
            "match_date": raw_date,
            "home_team": (home_c.get("team") or {}).get("displayName") or (home_c.get("team") or {}).get("shortDisplayName") or "",
            "away_team": (away_c.get("team") or {}).get("displayName") or (away_c.get("team") or {}).get("shortDisplayName") or "",
            "home_pts": h_pts,
            "away_pts": a_pts,
            "home_q1": h_ls[0] if len(h_ls) > 0 else None,
            "away_q1": a_ls[0] if len(a_ls) > 0 else None,
            "home_q2": h_ls[1] if len(h_ls) > 1 else None,
            "away_q2": a_ls[1] if len(a_ls) > 1 else None,
            "home_q3": h_ls[2] if len(h_ls) > 2 else None,
            "away_q3": a_ls[2] if len(a_ls) > 2 else None,
            "home_q4": h_ls[3] if len(h_ls) > 3 else None,
            "away_q4": a_ls[3] if len(a_ls) > 3 else None,
            "went_ot": went_ot,
            "home_fga": _stat_int(h_stats, "fieldGoalsAttempted", "fieldGoalsMade-fieldGoalsAttempted"),
            "home_fta": _stat_int(h_stats, "freeThrowsAttempted", "freeThrowsMade-freeThrowsAttempted"),
            "home_orb": _stat_int(h_stats, "offensiveRebounds"),
            "home_tov": _stat_int(h_stats, "turnovers", "totalTurnovers"),
            "away_fga": _stat_int(a_stats, "fieldGoalsAttempted", "fieldGoalsMade-fieldGoalsAttempted"),
            "away_fta": _stat_int(a_stats, "freeThrowsAttempted", "freeThrowsMade-freeThrowsAttempted"),
            "away_orb": _stat_int(a_stats, "offensiveRebounds"),
            "away_tov": _stat_int(a_stats, "turnovers", "totalTurnovers"),
            "odds_h": odds_h,
            "odds_a": odds_a,
            "spread_line": spread_line,
            "odds_spread_h": 1.91 if spread_line is not None else None,
            "odds_spread_a": 1.91 if spread_line is not None else None,
            "total_line": total_line,
            "odds_over": 1.91 if total_line is not None else None,
            "odds_under": 1.91 if total_line is not None else None,
            "close_h": odds_h,
            "close_a": odds_a,
        })
    return [r for r in rows if r["home_team"] and r["away_team"]]


def upsert_rows(con, rows: list[dict]) -> int:
    if not rows:
        return 0
    for r in rows:
        r["home_team"] = normalize_team(r["home_team"], con, sport_id="sr:sport:2")
        r["away_team"] = normalize_team(r["away_team"], con, sport_id="sr:sport:2")
    con.executemany(
        """INSERT INTO historical_bb_matches(
               source, league_code, season, match_date, home_team, away_team,
               home_pts, away_pts,
               home_q1, away_q1, home_q2, away_q2, home_q3, away_q3, home_q4, away_q4, went_ot,
               home_fga, home_fta, home_orb, home_tov,
               away_fga, away_fta, away_orb, away_tov,
               odds_h, odds_a, spread_line, odds_spread_h, odds_spread_a,
               total_line, odds_over, odds_under, close_h, close_a
           ) VALUES (
               :source, :league_code, :season, :match_date, :home_team, :away_team,
               :home_pts, :away_pts,
               :home_q1, :away_q1, :home_q2, :away_q2, :home_q3, :away_q3, :home_q4, :away_q4, :went_ot,
               :home_fga, :home_fta, :home_orb, :home_tov,
               :away_fga, :away_fta, :away_orb, :away_tov,
               :odds_h, :odds_a, :spread_line, :odds_spread_h, :odds_spread_a,
               :total_line, :odds_over, :odds_under, :close_h, :close_a
           )
           ON CONFLICT(league_code, match_date, home_team, away_team) DO UPDATE SET
               home_pts = excluded.home_pts,
               away_pts = excluded.away_pts,
               went_ot = COALESCE(excluded.went_ot, historical_bb_matches.went_ot),
               odds_h = COALESCE(excluded.odds_h, historical_bb_matches.odds_h),
               odds_a = COALESCE(excluded.odds_a, historical_bb_matches.odds_a),
               spread_line = COALESCE(excluded.spread_line, historical_bb_matches.spread_line),
               odds_spread_h = COALESCE(excluded.odds_spread_h, historical_bb_matches.odds_spread_h),
               odds_spread_a = COALESCE(excluded.odds_spread_a, historical_bb_matches.odds_spread_a),
               total_line = COALESCE(excluded.total_line, historical_bb_matches.total_line),
               odds_over = COALESCE(excluded.odds_over, historical_bb_matches.odds_over),
               odds_under = COALESCE(excluded.odds_under, historical_bb_matches.odds_under),
               close_h = COALESCE(excluded.close_h, historical_bb_matches.close_h),
               close_a = COALESCE(excluded.close_a, historical_bb_matches.close_a)""",
        rows,
    )
    con.commit()
    return len(rows)


def fetch_recent(con, league_code: str = "NBA", days_back: int = 30) -> int:
    """Fetch completed basketball matches from ESPN's scoreboard API over the last `days_back` days."""
    entry = BB_LEAGUES.get(league_code)
    if not entry or not entry[0]:
        return 0
    slug = entry[0]
    today = datetime.datetime.now(datetime.timezone.utc).date()
    start = today - datetime.timedelta(days=max(1, min(days_back, 120)))
    # ESPN scoreboard handles date ranges up to ~30 days reliably per request; chunk by 25 days
    all_rows = []
    cur = start
    while cur <= today:
        end_chunk = min(today, cur + datetime.timedelta(days=24))
        date_range = f"{cur.strftime('%Y%m%d')}-{end_chunk.strftime('%Y%m%d')}"
        url = SCOREBOARD_URL.format(slug=slug, yyyymmdd=date_range)
        req = urllib.request.Request(url, headers={"User-Agent": "CodeMatch/3.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        all_rows.extend(parse_espn_scoreboard(data, league_code, _season_for_date(end_chunk)))
        cur = end_chunk + datetime.timedelta(days=1)
    return upsert_rows(con, all_rows)


def _normalize_date(raw: str) -> str | None:
    s = (raw or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def import_csv_text(con, text: str, league_code: str = "NBA", season: str = "2526") -> int:
    """Import basketball CSV data into `historical_bb_matches`."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return 0
    fmap = {f.strip().lower(): f for f in reader.fieldnames if f}

    def get(row, *keys):
        for k in keys:
            orig = fmap.get(k)
            if orig and row.get(orig) not in (None, ""):
                return row[orig].strip()
        return None

    rows = []
    for raw in reader:
        mdate = _normalize_date(get(raw, "match_date", "date", "game_date"))
        home = get(raw, "home_team", "home", "hometeam")
        away = get(raw, "away_team", "away", "awayteam")
        h_pts = _int_or_none(get(raw, "home_pts", "pts_home", "home_score", "fthg"))
        a_pts = _int_or_none(get(raw, "away_pts", "pts_away", "away_score", "ftag"))
        if not (mdate and home and away and h_pts is not None and a_pts is not None):
            continue
        rows.append({
            "source": "csv",
            "league_code": league_code,
            "season": get(raw, "season") or season,
            "match_date": mdate,
            "home_team": home,
            "away_team": away,
            "home_pts": h_pts,
            "away_pts": a_pts,
            "home_q1": _int_or_none(get(raw, "home_q1", "q1_h")),
            "away_q1": _int_or_none(get(raw, "away_q1", "q1_a")),
            "home_q2": _int_or_none(get(raw, "home_q2", "q2_h")),
            "away_q2": _int_or_none(get(raw, "away_q2", "q2_a")),
            "home_q3": _int_or_none(get(raw, "home_q3", "q3_h")),
            "away_q3": _int_or_none(get(raw, "away_q3", "q3_a")),
            "home_q4": _int_or_none(get(raw, "home_q4", "q4_h")),
            "away_q4": _int_or_none(get(raw, "away_q4", "q4_a")),
            "went_ot": _int_or_none(get(raw, "went_ot", "ot")) or 0,
            "home_fga": _int_or_none(get(raw, "home_fga", "fga_h")),
            "home_fta": _int_or_none(get(raw, "home_fta", "fta_h")),
            "home_orb": _int_or_none(get(raw, "home_orb", "orb_h")),
            "home_tov": _int_or_none(get(raw, "home_tov", "tov_h")),
            "away_fga": _int_or_none(get(raw, "away_fga", "fga_a")),
            "away_fta": _int_or_none(get(raw, "away_fta", "fta_a")),
            "away_orb": _int_or_none(get(raw, "away_orb", "orb_a")),
            "away_tov": _int_or_none(get(raw, "away_tov", "tov_a")),
            "odds_h": _float_or_none(get(raw, "odds_h", "ml_home", "home_odds")),
            "odds_a": _float_or_none(get(raw, "odds_a", "ml_away", "away_odds")),
            "spread_line": _float_or_none(get(raw, "spread_line", "spread", "hcp")),
            "odds_spread_h": _float_or_none(get(raw, "odds_spread_h", "spread_odds_h")),
            "odds_spread_a": _float_or_none(get(raw, "odds_spread_a", "spread_odds_a")),
            "total_line": _float_or_none(get(raw, "total_line", "total", "ou_line")),
            "odds_over": _float_or_none(get(raw, "odds_over", "over_odds")),
            "odds_under": _float_or_none(get(raw, "odds_under", "under_odds")),
            "close_h": _float_or_none(get(raw, "close_h")),
            "close_a": _float_or_none(get(raw, "close_a")),
        })
    return upsert_rows(con, rows)


def sync_settled_events(con) -> int:
    """Sync finished SportyBet basketball events (`results` + `events` + `result_periods`) into `historical_bb_matches`."""
    settled = con.execute("""
        SELECT e.event_id, e.tournament_id, e.home, e.away, e.start_ms,
               r.h1, r.a1, r.h2, r.a2,
               rp.period_json, rp.went_ot
        FROM events e
        JOIN results r ON r.event_id = e.event_id
        LEFT JOIN result_periods rp ON rp.event_id = e.event_id
        WHERE e.sport_id = 'sr:sport:2'
    """).fetchall()
    if not settled:
        return 0
    rows = []
    for ev in settled:
        lg = TOURNAMENT_TO_BB_LEAGUE.get(ev["tournament_id"])
        if not lg:
            continue
        dt = datetime.datetime.fromtimestamp((ev["start_ms"] or 0) / 1000.0, datetime.timezone.utc).date()
        h_pts = int(ev["h1"]) + int(ev["h2"])
        a_pts = int(ev["a1"]) + int(ev["a2"])

        p_rows = [
            dict(pr) for pr in con.execute(
                "SELECT label, odds, prob, spec FROM picks WHERE event_id = ? AND family IN ('lines', 'totals')",
                (ev["event_id"],),
            ).fetchall()
        ]
        odds_h = odds_a = None
        for pr in p_rows:
            if pr["label"] == "Winner (incl. OT): Home":
                odds_h = pr["odds"]
            elif pr["label"] == "Winner (incl. OT): Away":
                odds_a = pr["odds"]

        # Extract balanced Handicap (incl. OT) and Total (incl. OT)
        spread_line = odds_sp_h = odds_sp_a = None
        sp_cands = [pr for pr in p_rows if pr["label"].startswith("Handicap (incl. OT): Home (")]
        if sp_cands:
            best_sp = min(sp_cands, key=lambda pr: abs((pr["prob"] or 0.5) - 0.5))
            try:
                spread_line = float(best_sp["label"].rsplit("(", 1)[1].rstrip(")"))
                away_sp = next(
                    (pr for pr in p_rows if pr["label"] == f"Handicap (incl. OT): Away ({-spread_line:+g})"),
                    None,
                ) or next(
                    (pr for pr in p_rows if pr["label"].startswith("Handicap (incl. OT): Away (") and pr["spec"] == best_sp["spec"]),
                    None,
                )
                if away_sp:
                    odds_sp_h, odds_sp_a = best_sp["odds"], away_sp["odds"]
            except (IndexError, ValueError):
                spread_line = None

        total_line = odds_ov = odds_un = None
        tot_cands = [pr for pr in p_rows if pr["label"].startswith("Total (incl. OT): Over ")]
        if tot_cands:
            best_tot = min(tot_cands, key=lambda pr: abs((pr["prob"] or 0.5) - 0.5))
            try:
                l_str = best_tot["label"].split("Over ", 1)[1]
                total_line = float(l_str)
                un_p = next((pr for pr in p_rows if pr["label"] == f"Total (incl. OT): Under {l_str}"), None)
                if un_p:
                    odds_ov, odds_un = best_tot["odds"], un_p["odds"]
            except (IndexError, ValueError):
                total_line = None

        qs = [None] * 8
        went_ot = int(ev["went_ot"] or 0)
        if ev["period_json"]:
            try:
                pdata = json.loads(ev["period_json"])
                q_list = pdata.get("quarters") or []
                for qi in range(min(4, len(q_list))):
                    qs[qi * 2] = q_list[qi][0]
                    qs[qi * 2 + 1] = q_list[qi][1]
            except Exception:
                pass

        rows.append({
            "source": "sportybet",
            "league_code": lg,
            "season": _season_for_date(dt),
            "match_date": dt.isoformat(),
            "home_team": ev["home"],
            "away_team": ev["away"],
            "home_pts": h_pts,
            "away_pts": a_pts,
            "home_q1": qs[0], "away_q1": qs[1], "home_q2": qs[2], "away_q2": qs[3],
            "home_q3": qs[4], "away_q3": qs[5], "home_q4": qs[6], "away_q4": qs[7],
            "went_ot": went_ot,
            "home_fga": None, "home_fta": None, "home_orb": None, "home_tov": None,
            "away_fga": None, "away_fta": None, "away_orb": None, "away_tov": None,
            "odds_h": odds_h, "odds_a": odds_a,
            "spread_line": spread_line, "odds_spread_h": odds_sp_h, "odds_spread_a": odds_sp_a,
            "total_line": total_line, "odds_over": odds_ov, "odds_under": odds_un,
            "close_h": odds_h, "close_a": odds_a,
        })
    return upsert_rows(con, rows)
