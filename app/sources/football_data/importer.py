"""Import historical match results, stats, and closing odds from football-data.co.uk CSVs."""
import csv
import datetime
import gzip
import io
import urllib.request
from typing import Any

LEAGUES = {
    "E0": "Premier League",
    "E1": "Championship",
    "SP1": "La Liga",
    "D1": "Bundesliga",
    "I1": "Serie A",
    "F1": "Ligue 1",
    "N1": "Eredivisie",
    "P1": "Primeira Liga",
    "B1": "Belgian Pro League",
    "T1": "Super Lig",
    "SC0": "Scottish Premiership",
    "G1": "Greece Super League",
}


def _to_int(val: Any) -> int | None:
    s = str(val or "").strip()
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _to_float(val: Any) -> float | None:
    s = str(val or "").strip()
    if not s:
        return None
    try:
        x = float(s)
        return x if x > 0 else None
    except ValueError:
        return None


def _first_float(row: dict, *keys: str) -> float | None:
    for k in keys:
        if k in row:
            v = _to_float(row[k])
            if v is not None:
                return v
    return None


def _parse_date(raw: str) -> str | None:
    s = (raw or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_csv(csv_text: str, league_code: str, season: str) -> list[dict]:
    """Parse a football-data.co.uk CSV string into normalized match dicts."""
    # Strip UTF-8 BOM if present
    text = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for raw in reader:
        home = (raw.get("HomeTeam") or raw.get("Home") or "").strip()
        away = (raw.get("AwayTeam") or raw.get("Away") or "").strip()
        mdate = _parse_date(raw.get("Date") or "")
        fthg = _to_int(raw.get("FTHG") or raw.get("HG"))
        ftag = _to_int(raw.get("FTAG") or raw.get("AG"))
        if not home or not away or not mdate or fthg is None or ftag is None:
            continue

        rows.append({
            "source": "football-data",
            "league_code": (raw.get("Div") or league_code).strip(),
            "season": str(season).strip(),
            "match_date": mdate,
            "home_team": home,
            "away_team": away,
            "fthg": fthg,
            "ftag": ftag,
            "hthg": _to_int(raw.get("HTHG")),
            "htag": _to_int(raw.get("HTAG")),
            "hs": _to_int(raw.get("HS")),
            "as_": _to_int(raw.get("AS")),
            "hst": _to_int(raw.get("HST")),
            "ast": _to_int(raw.get("AST")),
            "hc": _to_int(raw.get("HC")),
            "ac": _to_int(raw.get("AC")),
            "hy": _to_int(raw.get("HY")),
            "ay": _to_int(raw.get("AY")),
            "hr": _to_int(raw.get("HR")),
            "ar": _to_int(raw.get("AR")),
            "odds_h": _first_float(raw, "AvgH", "B365H", "PSH", "WHH"),
            "odds_d": _first_float(raw, "AvgD", "B365D", "PSD", "WHD"),
            "odds_a": _first_float(raw, "AvgA", "B365A", "PSA", "WHA"),
            "odds_o25": _first_float(raw, "Avg>2.5", "B365>2.5", "P>2.5"),
            "odds_u25": _first_float(raw, "Avg<2.5", "B365<2.5", "P<2.5"),
            "close_h": _first_float(raw, "PSCH", "AvgCH", "B365CH"),
            "close_d": _first_float(raw, "PSCD", "AvgCD", "B365CD"),
            "close_a": _first_float(raw, "PSCA", "AvgCA", "B365CA"),
        })
    return rows


def import_csv_text(con, csv_text: str, league_code: str, season: str) -> int:
    """Parse and upsert historical matches into SQLite. Returns count of rows upserted."""
    rows = parse_csv(csv_text, league_code, season)
    if not rows:
        return 0
    con.executemany(
        """INSERT INTO historical_matches(
               source, league_code, season, match_date, home_team, away_team,
               fthg, ftag, hthg, htag, hs, as_, hst, ast, hc, ac, hy, ay, hr, ar,
               odds_h, odds_d, odds_a, odds_o25, odds_u25, close_h, close_d, close_a
           ) VALUES(
               :source, :league_code, :season, :match_date, :home_team, :away_team,
               :fthg, :ftag, :hthg, :htag, :hs, :as_, :hst, :ast, :hc, :ac, :hy, :ay, :hr, :ar,
               :odds_h, :odds_d, :odds_a, :odds_o25, :odds_u25, :close_h, :close_d, :close_a
           )
           ON CONFLICT(league_code, match_date, home_team, away_team) DO UPDATE SET
               fthg=excluded.fthg, ftag=excluded.ftag,
               hthg=COALESCE(excluded.hthg, historical_matches.hthg),
               htag=COALESCE(excluded.htag, historical_matches.htag),
               hs=COALESCE(excluded.hs, historical_matches.hs),
               as_=COALESCE(excluded.as_, historical_matches.as_),
               hst=COALESCE(excluded.hst, historical_matches.hst),
               ast=COALESCE(excluded.ast, historical_matches.ast),
               hc=COALESCE(excluded.hc, historical_matches.hc),
               ac=COALESCE(excluded.ac, historical_matches.ac),
               hy=COALESCE(excluded.hy, historical_matches.hy),
               ay=COALESCE(excluded.ay, historical_matches.ay),
               hr=COALESCE(excluded.hr, historical_matches.hr),
               ar=COALESCE(excluded.ar, historical_matches.ar),
               odds_h=COALESCE(excluded.odds_h, historical_matches.odds_h),
               odds_d=COALESCE(excluded.odds_d, historical_matches.odds_d),
               odds_a=COALESCE(excluded.odds_a, historical_matches.odds_a),
               odds_o25=COALESCE(excluded.odds_o25, historical_matches.odds_o25),
               odds_u25=COALESCE(excluded.odds_u25, historical_matches.odds_u25),
               close_h=COALESCE(excluded.close_h, historical_matches.close_h),
               close_d=COALESCE(excluded.close_d, historical_matches.close_d),
               close_a=COALESCE(excluded.close_a, historical_matches.close_a)""",
        rows,
    )
    con.commit()
    return len(rows)


def fetch_and_import(con, league_code: str, season: str, timeout: int = 20) -> int:
    """Download a season CSV from football-data.co.uk (e.g. season='2425', league_code='E0')
    with gzip compression and upsert it into historical_matches."""
    url = f"https://www.football-data.co.uk/mmz4281/{season}/{league_code}.csv"
    req = urllib.request.Request(url, headers={
        "User-Agent": "CodeMatch/3.0",
        "Accept-Encoding": "gzip, deflate",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_bytes = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw_bytes = gzip.decompress(raw_bytes)
        csv_text = raw_bytes.decode("utf-8", errors="replace")
    return import_csv_text(con, csv_text, league_code, season)


_TOURNAMENT_TO_CODE = {
    "premier league": "E0",
    "championship": "E1",
    "laliga": "SP1",
    "la liga": "SP1",
    "bundesliga": "D1",
    "serie a": "I1",
    "ligue 1": "F1",
    "eredivisie": "N1",
    "primeira liga": "P1",
    "liga portugal": "P1",
    "premiership": "SC0",
    "super lig": "T1",
    "uefa champions league": "UCL",
    "uefa europa league": "UEL",
}


def sync_settled_events(con) -> int:
    """Upsert finished SportyBet `results` + `events` into `historical_matches`
    so Elo and Dixon-Coles stay current between external CSV/API updates."""
    from ...analysis.features import normalize_team
    evs = con.execute(
        """SELECT e.home, e.away, e.tournament, e.start_ms, r.h1, r.a1, r.h2, r.a2
           FROM results r
           JOIN events e ON e.event_id = r.event_id
           WHERE r.h1 IS NOT NULL AND r.a1 IS NOT NULL
             AND r.h2 IS NOT NULL AND r.a2 IS NOT NULL
             AND e.start_ms IS NOT NULL"""
    ).fetchall()
    if not evs:
        return 0
    rows = []
    for e in evs:
        dt = datetime.datetime.fromtimestamp(e["start_ms"] / 1000.0, tz=datetime.timezone.utc).date()
        t_low = (e["tournament"] or "").strip().lower()
        lg = next((code for key, code in _TOURNAMENT_TO_CODE.items() if key in t_low), None)
        if not lg:
            lg = (e["tournament"] or "SB").strip()[:16] or "SB"
        y = dt.year if dt.month >= 7 else dt.year - 1
        season = f"{y % 100:02d}{(y + 1) % 100:02d}"
        rows.append((
            "sportybet", lg, season, dt.isoformat(),
            normalize_team(e["home"], con), normalize_team(e["away"], con),
            int(e["h1"]) + int(e["h2"]), int(e["a1"]) + int(e["a2"]),
            int(e["h1"]), int(e["a1"]),
        ))
    con.executemany(
        """INSERT OR IGNORE INTO historical_matches(
               source, league_code, season, match_date, home_team, away_team,
               fthg, ftag, hthg, htag
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    con.commit()
    return len(rows)
