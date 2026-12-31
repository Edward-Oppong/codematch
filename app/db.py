"""SQLite database: one connection per request, schema created and upgraded on first use."""
import json
import os
import sqlite3
import time
import zlib
import threading

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS codes(code TEXT PRIMARY KEY, fetched_at INTEGER, n_selections INTEGER, source TEXT,
    popularity INTEGER);
CREATE TABLE IF NOT EXISTS selections(
    code TEXT, sel_key TEXT, event_id TEXT, match TEXT, league TEXT,
    market TEXT, pick TEXT, odds REAL, start_ms INTEGER,
    market_id TEXT, specifier TEXT, outcome_id TEXT, prob REAL, pick_type TEXT,
    PRIMARY KEY(code, sel_key));
CREATE INDEX IF NOT EXISTS sel_code ON selections(code);
CREATE INDEX IF NOT EXISTS sel_start ON selections(start_ms);
CREATE INDEX IF NOT EXISTS sel_ev ON selections(event_id);
CREATE TABLE IF NOT EXISTS blobs(key TEXT PRIMARY KEY, kind TEXT, saved_at INTEGER, n INTEGER, name TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS events(
    event_id TEXT PRIMARY KEY, tournament_id TEXT, tournament TEXT, category TEXT, home TEXT, away TEXT,
    start_ms INTEGER, n_markets INTEGER, saved_at INTEGER, body TEXT, sport_id TEXT DEFAULT 'sr:sport:1');
CREATE INDEX IF NOT EXISTS events_start ON events(start_ms);
CREATE INDEX IF NOT EXISTS events_tour ON events(tournament_id);
CREATE INDEX IF NOT EXISTS events_sport ON events(sport_id, start_ms);
CREATE TABLE IF NOT EXISTS history(event_id TEXT, family TEXT, label TEXT, odds REAL, prob REAL, ts INTEGER);
CREATE INDEX IF NOT EXISTS history_ev ON history(event_id, label);
CREATE INDEX IF NOT EXISTS history_ts ON history(event_id, ts);
CREATE TABLE IF NOT EXISTS results(
    event_id TEXT PRIMARY KEY, h1 INTEGER, a1 INTEGER, h2 INTEGER, a2 INTEGER, saved_at INTEGER);
CREATE TABLE IF NOT EXISTS leg_results(
    code TEXT, sel_key TEXT, status TEXT, PRIMARY KEY(code, sel_key));
CREATE TABLE IF NOT EXISTS picks(
    event_id TEXT, family TEXT, label TEXT, odds REAL, prob REAL, ret REAL, push INTEGER, cond INTEGER,
    push_prob REAL, refund_on TEXT, mid TEXT, spec TEXT, oid TEXT,
    odesc TEXT, bkey TEXT, cat TEXT, side TEXT, bname TEXT, prob_ok INTEGER, mkt_kept REAL, mkt_at INTEGER);
CREATE INDEX IF NOT EXISTS picks_ev ON picks(event_id, family);
CREATE INDEX IF NOT EXISTS picks_bkey ON picks(bkey, event_id);
CREATE INDEX IF NOT EXISTS picks_val ON picks(prob_ok, cond, ret, prob);
CREATE TABLE IF NOT EXISTS market_kinds(event_id TEXT, mid TEXT, name TEXT, grp TEXT, cost REAL, saved_at INTEGER);
CREATE INDEX IF NOT EXISTS market_kinds_ev ON market_kinds(event_id);
CREATE TABLE IF NOT EXISTS type_bets(event_id TEXT, type TEXT, label TEXT, family TEXT, odds REAL, prob REAL, push_prob REAL, ret REAL, mid TEXT, spec TEXT,
    oid TEXT, odesc TEXT, raw INTEGER, mkt_at INTEGER, saved_at INTEGER);
CREATE INDEX IF NOT EXISTS type_bets_ev ON type_bets(event_id);
CREATE TABLE IF NOT EXISTS type_log(event_id TEXT, type TEXT, label TEXT, odds REAL, prob REAL, mid TEXT, spec TEXT, odesc TEXT, ts INTEGER, PRIMARY KEY(event_id, type));
CREATE TABLE IF NOT EXISTS outside_odds(event_id TEXT, market TEXT, line REAL, side TEXT, chance REAL, odds REAL, source TEXT, at INTEGER, PRIMARY KEY(event_id, market, line, side));
CREATE TABLE IF NOT EXISTS outside_gap(event_id TEXT, league TEXT, type TEXT, label TEXT, odds REAL, gap REAL, at INTEGER, PRIMARY KEY(event_id, label));
CREATE TABLE IF NOT EXISTS match_counts(event_id TEXT PRIMARY KEY, hc INTEGER, ac INTEGER, hy INTEGER, ay INTEGER, hr INTEGER, ar INTEGER, at INTEGER);
CREATE TABLE IF NOT EXISTS season_goals(season_id TEXT, match_id INTEGER, at INTEGER, team_id INTEGER, player TEXT, said TEXT, minute INTEGER, own INTEGER, pen INTEGER);
CREATE INDEX IF NOT EXISTS season_goals_team ON season_goals(team_id, at);
CREATE TABLE IF NOT EXISTS market_rules(sport TEXT, mid TEXT, rule TEXT, PRIMARY KEY(sport, mid));
CREATE TABLE IF NOT EXISTS season_strength(season_id TEXT, team_id INTEGER, rating REAL, games INTEGER, fetched_at INTEGER, PRIMARY KEY(season_id, team_id));
CREATE TABLE IF NOT EXISTS made_codes(code TEXT PRIMARY KEY, made_at INTEGER);
CREATE TABLE IF NOT EXISTS priced_at(event_id TEXT PRIMARY KEY, saved_at INTEGER, banned INTEGER);
CREATE TABLE IF NOT EXISTS hub_outcomes(
    code TEXT PRIMARY KEY, popularity INTEGER, prob REAL, ret REAL, status TEXT, multiplier REAL, n_legs INTEGER,
    settled_at INTEGER);
CREATE TABLE IF NOT EXISTS bets(
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, stake REAL, placed_at INTEGER, payout REAL);
CREATE TABLE IF NOT EXISTS rollovers(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT,
    start_stake REAL,
    target_odds REAL,
    target_amount REAL,
    current_step INTEGER DEFAULT 0,
    current_stake REAL,
    status TEXT DEFAULT 'active',
    created_at INTEGER,
    updated_at INTEGER);
CREATE TABLE IF NOT EXISTS rollover_steps(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rollover_id INTEGER,
    step INTEGER,
    stake REAL,
    odds REAL,
    result TEXT,
    payout REAL,
    note TEXT,
    played_at INTEGER);
CREATE INDEX IF NOT EXISTS rollover_steps_rid ON rollover_steps(rollover_id);
CREATE TABLE IF NOT EXISTS shown_marks(event_id TEXT, label TEXT, status TEXT, PRIMARY KEY(event_id, label));
CREATE TABLE IF NOT EXISTS shown_picks(
    event_id TEXT, label TEXT, sport TEXT, home TEXT, away TEXT, start_ms INTEGER, mid TEXT, spec TEXT, odesc TEXT,
    verdict TEXT, odds REAL, prob REAL, adjusted REAL, shown_at INTEGER, PRIMARY KEY(event_id, label));
"""

HIST_SCHEMA = """
CREATE TABLE IF NOT EXISTS historical_matches(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT DEFAULT 'football-data',
    league_code TEXT NOT NULL,
    season TEXT NOT NULL,
    match_date TEXT NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    fthg INTEGER NOT NULL,
    ftag INTEGER NOT NULL,
    hthg INTEGER,
    htag INTEGER,
    hs INTEGER,
    as_ INTEGER,
    hst INTEGER,
    ast INTEGER,
    hc INTEGER,
    ac INTEGER,
    hy INTEGER,
    ay INTEGER,
    hr INTEGER,
    ar INTEGER,
    odds_h REAL,
    odds_d REAL,
    odds_a REAL,
    odds_o25 REAL,
    odds_u25 REAL,
    close_h REAL,
    close_d REAL,
    close_a REAL,
    UNIQUE(league_code, match_date, home_team, away_team)
);
CREATE INDEX IF NOT EXISTS hist_league_date ON historical_matches(league_code, match_date);
CREATE INDEX IF NOT EXISTS hist_teams ON historical_matches(home_team, away_team);
CREATE INDEX IF NOT EXISTS hist_date ON historical_matches(match_date);

CREATE TABLE IF NOT EXISTS team_aliases(
    alias TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS team_aliases_sport(
    alias TEXT NOT NULL,
    sport_id TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    PRIMARY KEY(alias, sport_id)
);

CREATE TABLE IF NOT EXISTS result_periods(
    event_id TEXT PRIMARY KEY,
    period_json TEXT,
    reg_h INTEGER,
    reg_a INTEGER,
    went_ot INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS model_predictions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_name TEXT NOT NULL,
    event_id TEXT,
    league_code TEXT,
    match_date TEXT NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    market TEXT NOT NULL,
    outcome TEXT NOT NULL,
    model_prob REAL NOT NULL,
    market_prob REAL,
    odds REAL,
    actual_outcome INTEGER,
    created_at INTEGER
);
CREATE INDEX IF NOT EXISTS mp_model_date ON model_predictions(model_name, match_date);

CREATE TABLE IF NOT EXISTS team_form_cache(
    team_id INTEGER PRIMARY KEY,
    team_name TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    form_3 REAL,
    form_5 REAL,
    form_7 REAL,
    recent_json TEXT
);

CREATE TABLE IF NOT EXISTS h2h_cache(
    pair_key TEXT PRIMARY KEY,
    team1_id TEXT,
    team2_id TEXT,
    fetched_at INTEGER NOT NULL,
    matches_json TEXT
);

CREATE TABLE IF NOT EXISTS team_lineup_cache(
    team_id INTEGER NOT NULL,
    season_id TEXT NOT NULL DEFAULT '',
    sport_id TEXT DEFAULT 'sr:sport:1',
    team_name TEXT DEFAULT '',
    formation TEXT DEFAULT '',
    n_starters INTEGER DEFAULT 0,
    avg_minutes REAL,
    total_market_value REAL,
    players_json TEXT,
    fetched_at INTEGER NOT NULL,
    PRIMARY KEY(team_id, season_id)
);

CREATE TABLE IF NOT EXISTS season_team_stats(
    season_id TEXT NOT NULL,
    team_id INTEGER NOT NULL,
    team_name TEXT DEFAULT '',
    sport_id TEXT DEFAULT 'sr:sport:1',
    fetched_at INTEGER NOT NULL,
    stats_json TEXT,
    PRIMARY KEY(season_id, team_id)
);

CREATE TABLE IF NOT EXISTS season_overunder_cache(
    season_id TEXT NOT NULL,
    team_id INTEGER NOT NULL,
    fetched_at INTEGER NOT NULL,
    ou_json TEXT,
    PRIMARY KEY(season_id, team_id)
);

CREATE TABLE IF NOT EXISTS season_topscorers(
    season_id TEXT PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    players_json TEXT
);

CREATE TABLE IF NOT EXISTS team_discipline_scoring(
    team_id INTEGER NOT NULL,
    season_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    data_json TEXT,
    PRIMARY KEY(team_id, season_id, kind)
);

CREATE TABLE IF NOT EXISTS match_intel_cache(
    match_id INTEGER PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    referee_name TEXT DEFAULT '',
    info_json TEXT,
    funfacts_json TEXT,
    squads_json TEXT,
    live_json TEXT,
    timeline_json TEXT,
    situation_json TEXT
);

CREATE TABLE IF NOT EXISTS league_standings(
    tournament_id TEXT NOT NULL,
    team_name TEXT NOT NULL,
    pos INTEGER, played INTEGER, won INTEGER, drawn INTEGER, lost INTEGER,
    gf INTEGER, ga INTEGER, gd INTEGER, points INTEGER,
    pos_home INTEGER, pos_away INTEGER,
    played_home INTEGER, played_away INTEGER,
    gf_home INTEGER, ga_home INTEGER,
    gf_away INTEGER, ga_away INTEGER,
    points_home INTEGER, points_away INTEGER,
    fetched_at INTEGER,
    PRIMARY KEY(tournament_id, team_name)
);

CREATE TABLE IF NOT EXISTS historical_bb_matches(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT DEFAULT 'csv',
    league_code TEXT NOT NULL,
    season TEXT NOT NULL,
    match_date TEXT NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    home_pts INTEGER NOT NULL,
    away_pts INTEGER NOT NULL,
    home_q1 INTEGER,
    away_q1 INTEGER,
    home_q2 INTEGER,
    away_q2 INTEGER,
    home_q3 INTEGER,
    away_q3 INTEGER,
    home_q4 INTEGER,
    away_q4 INTEGER,
    went_ot INTEGER DEFAULT 0,
    home_fga INTEGER,
    home_fta INTEGER,
    home_orb INTEGER,
    home_tov INTEGER,
    away_fga INTEGER,
    away_fta INTEGER,
    away_orb INTEGER,
    away_tov INTEGER,
    odds_h REAL,
    odds_a REAL,
    spread_line REAL,
    odds_spread_h REAL,
    odds_spread_a REAL,
    total_line REAL,
    odds_over REAL,
    odds_under REAL,
    close_h REAL,
    close_a REAL,
    UNIQUE(league_code, match_date, home_team, away_team)
);
CREATE INDEX IF NOT EXISTS hist_bb_league_date ON historical_bb_matches(league_code, match_date);
CREATE INDEX IF NOT EXISTS hist_bb_teams ON historical_bb_matches(home_team, away_team);
"""

SCHEMA = SCHEMA + HIST_SCHEMA


_SCHEMA_LOCK = threading.Lock()          # two pages opening a new database at once must not both build it


def _ensure_schema(con):
    """Create schema on fresh database and run upgrades if needed."""
    with _SCHEMA_LOCK:
        _build_schema(con)


def _build_schema(con):
    _before_schema(con)
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "events" not in have:
        con.executescript(SCHEMA)
    else:
        _add_missing(con, have)
    _upgrade(con)


_WANTED = []                             # every table and index of SCHEMA as (table, kind, sql), read once from an empty database


def _add_missing(con, have):
    """A database saved by an older version gets the tables that came later, with their indexes. Tables it already has are left alone."""
    if not _WANTED:
        blank = sqlite3.connect(":memory:")
        blank.executescript(SCHEMA)
        _WANTED.extend(blank.execute("SELECT tbl_name, type, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                                     "ORDER BY type = 'index'").fetchall())
        blank.close()
    todo = [(t, kind, sql) for t, kind, sql in _WANTED if t not in have]
    for _, kind, sql in todo:
        for word in ("TABLE", "INDEX"):
            if sql.startswith(f"CREATE {word} "):
                sql = f"CREATE {word} IF NOT EXISTS " + sql[len(f"CREATE {word} "):]
        con.execute(sql)
    if todo:
        con.commit()


def pack(text):
    """A game's file as SportyBet sent it is about 1.7 MB of text. Squeezed it is a tenth of that, and every page that walks past it is quicker."""
    return zlib.compress(text.encode("utf-8"), 1)


def unpack(body):
    """The text of a kept file, squeezed or (saved by a version before v63) as it is."""
    return zlib.decompress(body).decode("utf-8") if isinstance(body, bytes) else body


def squeeze(path, part=10):
    """Squeeze the files kept by an older version, a few at a time, so nothing else waits. Returns how many."""
    con, n = connect(path), 0
    try:
        ids = [r["event_id"] for r in con.execute("SELECT event_id FROM events WHERE typeof(body)='text'")]
        for i in range(0, len(ids), part):
            con.execute("BEGIN IMMEDIATE")
            for e in ids[i:i + part]:
                r = con.execute("SELECT body FROM events WHERE event_id=? AND typeof(body)='text'", (e,)).fetchone()
                if r:
                    con.execute("UPDATE events SET body=? WHERE event_id=?", (pack(r["body"]), e))
                    n += 1
            con.commit()
            time.sleep(0.05)
    finally:
        con.close()
    return n


def connect(path):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    con = sqlite3.connect(path, timeout=30.0)
    con.row_factory = sqlite3.Row
    con.create_function("unpack", 1, unpack)
    try:
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA busy_timeout = 30000")
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute("PRAGMA cache_size = -64000")
        con.execute("PRAGMA temp_store = MEMORY")
        con.execute("PRAGMA mmap_size = 268435456")
    except sqlite3.Error:
        pass
    _ensure_schema(con)
    return con


def _before_schema(con):
    """The saved picks are a cache of each game's prices: when their columns change, drop them (the schema then
    makes them again) and every game is priced again the first time a page needs it."""
    cols = {r["name"] for r in con.execute("PRAGMA table_info(picks)")}
    if cols and "bkey" not in cols:
        con.execute("DROP TABLE picks")
        con.execute("DROP TABLE IF EXISTS priced_at")
        con.commit()


def _upgrade(con):
    """Bring a database from the single-file version of the app up to date."""
    con.executescript(HIST_SCHEMA)
    # Sportradar GISMO stats tables (CodeMatch 3.1)
    for ddl in (
        """CREATE TABLE IF NOT EXISTS team_form_cache(
            team_id INTEGER PRIMARY KEY, team_name TEXT NOT NULL,
            fetched_at INTEGER NOT NULL, form_3 REAL, form_5 REAL, form_7 REAL,
            recent_json TEXT, sport_id TEXT DEFAULT 'sr:sport:1')""",
        """CREATE TABLE IF NOT EXISTS h2h_cache(
            pair_key TEXT PRIMARY KEY, team1_id TEXT, team2_id TEXT,
            fetched_at INTEGER NOT NULL, matches_json TEXT, sport_id TEXT DEFAULT 'sr:sport:1')""",
        """CREATE TABLE IF NOT EXISTS team_lineup_cache(
    team_id INTEGER NOT NULL,
    season_id TEXT NOT NULL DEFAULT '',
    sport_id TEXT DEFAULT 'sr:sport:1',
    team_name TEXT DEFAULT '',
    formation TEXT DEFAULT '',
    n_starters INTEGER DEFAULT 0,
    avg_minutes REAL,
    total_market_value REAL,
    players_json TEXT,
    fetched_at INTEGER NOT NULL,
    PRIMARY KEY(team_id, season_id)
);

CREATE TABLE IF NOT EXISTS season_team_stats(
    season_id TEXT NOT NULL,
    team_id INTEGER NOT NULL,
    team_name TEXT DEFAULT '',
    sport_id TEXT DEFAULT 'sr:sport:1',
    fetched_at INTEGER NOT NULL,
    stats_json TEXT,
    PRIMARY KEY(season_id, team_id)
);

CREATE TABLE IF NOT EXISTS season_overunder_cache(
    season_id TEXT NOT NULL,
    team_id INTEGER NOT NULL,
    fetched_at INTEGER NOT NULL,
    ou_json TEXT,
    PRIMARY KEY(season_id, team_id)
);

CREATE TABLE IF NOT EXISTS season_topscorers(
    season_id TEXT PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    players_json TEXT
);

CREATE TABLE IF NOT EXISTS team_discipline_scoring(
    team_id INTEGER NOT NULL,
    season_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    data_json TEXT,
    PRIMARY KEY(team_id, season_id, kind)
);

CREATE TABLE IF NOT EXISTS match_intel_cache(
    match_id INTEGER PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    referee_name TEXT DEFAULT '',
    info_json TEXT,
    funfacts_json TEXT,
    squads_json TEXT,
    live_json TEXT,
    timeline_json TEXT,
    situation_json TEXT
);

CREATE TABLE IF NOT EXISTS league_standings(
            tournament_id TEXT NOT NULL, team_name TEXT NOT NULL,
            pos INTEGER, played INTEGER, won INTEGER, drawn INTEGER, lost INTEGER,
            gf INTEGER, ga INTEGER, gd INTEGER, points INTEGER,
            pos_home INTEGER, pos_away INTEGER,
            played_home INTEGER, played_away INTEGER,
            gf_home INTEGER, ga_home INTEGER,
            gf_away INTEGER, ga_away INTEGER,
            points_home INTEGER, points_away INTEGER,
            fetched_at INTEGER,
            sport_id TEXT DEFAULT 'sr:sport:1',
            PRIMARY KEY(tournament_id, team_name))""",
        """CREATE TABLE IF NOT EXISTS team_lineup_cache(
            team_id INTEGER NOT NULL,
            season_id TEXT NOT NULL DEFAULT '',
            sport_id TEXT DEFAULT 'sr:sport:1',
            team_name TEXT DEFAULT '',
            formation TEXT DEFAULT '',
            n_starters INTEGER DEFAULT 0,
            avg_minutes REAL,
            total_market_value REAL,
            players_json TEXT,
            fetched_at INTEGER NOT NULL,
            PRIMARY KEY(team_id, season_id))""",
        """CREATE TABLE IF NOT EXISTS season_team_stats(
            season_id TEXT NOT NULL, team_id INTEGER NOT NULL, team_name TEXT DEFAULT '',
            sport_id TEXT DEFAULT 'sr:sport:1', fetched_at INTEGER NOT NULL, stats_json TEXT,
            PRIMARY KEY(season_id, team_id))""",
        """CREATE TABLE IF NOT EXISTS season_overunder_cache(
            season_id TEXT NOT NULL, team_id INTEGER NOT NULL, fetched_at INTEGER NOT NULL, ou_json TEXT,
            PRIMARY KEY(season_id, team_id))""",
        """CREATE TABLE IF NOT EXISTS season_topscorers(
            season_id TEXT PRIMARY KEY, fetched_at INTEGER NOT NULL, players_json TEXT)""",
        """CREATE TABLE IF NOT EXISTS team_discipline_scoring(
            team_id INTEGER NOT NULL, season_id TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL,
            fetched_at INTEGER NOT NULL, data_json TEXT, PRIMARY KEY(team_id, season_id, kind))""",
        """CREATE TABLE IF NOT EXISTS match_intel_cache(
            match_id INTEGER PRIMARY KEY, fetched_at INTEGER NOT NULL, referee_name TEXT DEFAULT '',
            info_json TEXT, funfacts_json TEXT, squads_json TEXT,
            live_json TEXT, timeline_json TEXT, situation_json TEXT)""",
    ):
        try:
            con.execute(ddl)
        except Exception:
            pass
    for tbl in ("team_form_cache", "h2h_cache", "league_standings"):
        cols = {r["name"] for r in con.execute(f"PRAGMA table_info({tbl})")}
        if cols and "sport_id" not in cols:
            con.execute(f"ALTER TABLE {tbl} ADD COLUMN sport_id TEXT DEFAULT 'sr:sport:1'")
    # the calendar: games SportyBet lists, before any of them is fetched (see fixtures.py)
    con.execute("""CREATE TABLE IF NOT EXISTS fixtures(event_id TEXT PRIMARY KEY, sport_id TEXT NOT NULL, tournament_id TEXT, tournament TEXT,
                   category TEXT, home TEXT, away TEXT, start_ms INTEGER, n_total INTEGER DEFAULT 0, simulated INTEGER DEFAULT 0,
                   seen_at INTEGER NOT NULL)""")
    con.execute("CREATE INDEX IF NOT EXISTS fixtures_when ON fixtures(sport_id, start_ms)")
    if "cut" not in {r["name"] for r in con.execute("PRAGMA table_info(fixtures)")}:
        con.execute("ALTER TABLE fixtures ADD COLUMN cut REAL")             # what SportyBet keeps of every 100 on who wins, from the calendar's own odds
    con.execute("CREATE TABLE IF NOT EXISTS my_codes(code TEXT PRIMARY KEY, added_at INTEGER, used INTEGER DEFAULT 0)")       # codes made here or pasted by him
    cols = {r["name"] for r in con.execute("PRAGMA table_info(shown_picks)")}
    if cols and "own" not in cols:
        con.execute("ALTER TABLE shown_picks ADD COLUMN own INTEGER")       # 1: found with the person's own choice of odds or wins
    have_ev = {r["name"] for r in con.execute("PRAGMA table_info(events)")}
    if "full_at" not in have_ev:
        con.execute("ALTER TABLE events ADD COLUMN full_at INTEGER")        # when every market of the game was last fetched
    if "sport_id" not in have_ev:
        con.execute("ALTER TABLE events ADD COLUMN sport_id TEXT DEFAULT 'sr:sport:1'")
        con.execute("UPDATE events SET sport_id='sr:sport:2' WHERE body LIKE '%\"sr:sport:2\"%'")
    con.execute("CREATE INDEX IF NOT EXISTS events_sport ON events(sport_id, start_ms)")
    if "mkt_at" not in {r["name"] for r in con.execute("PRAGMA table_info(picks)")}:
        con.execute("ALTER TABLE picks ADD COLUMN mkt_at INTEGER")      # when each pick's price was fetched
    have_ls = {r["name"] for r in con.execute("PRAGMA table_info(league_standings)")}
    for col in ("pos_home", "pos_away", "played_home", "played_away",
                "gf_home", "ga_home", "gf_away", "ga_away", "points_home", "points_away"):
        if col not in have_ls:
            con.execute(f"ALTER TABLE league_standings ADD COLUMN {col} INTEGER")
    have = {r["name"] for r in con.execute("PRAGMA table_info(selections)")}
    for col, typ in (("market_id", "TEXT"), ("specifier", "TEXT"), ("outcome_id", "TEXT"),
                     ("prob", "REAL"), ("pick_type", "TEXT")):
        if col not in have:
            con.execute(f"ALTER TABLE selections ADD COLUMN {col} {typ}")
    have = {r["name"] for r in con.execute("PRAGMA table_info(codes)")}
    for col, typ in (("source", "TEXT"), ("popularity", "INTEGER")):     # where a code came from (Code Hub)
        if col not in have:
            con.execute(f"ALTER TABLE codes ADD COLUMN {col} {typ}")
    con.execute("CREATE INDEX IF NOT EXISTS codes_src ON codes(source, fetched_at)")
    # the old version kept games as JSON blobs; move them into the events table
    old = con.execute("SELECT key, saved_at, body FROM blobs WHERE kind='event'").fetchall()
    if old:
        from . import store
        leagues = {}
        for r in con.execute("SELECT body FROM blobs WHERE kind='league'"):
            lg = json.loads(r["body"])
            for e in lg.get("events") or [{"eventId": i} for i in lg.get("eventIds", [])]:
                leagues[e["eventId"]] = {"id": lg.get("id"), "name": lg.get("name"), "category": lg.get("category")}
        for r in old:
            ev = json.loads(r["body"])
            store.save_event(con, ev, league=leagues.get(ev.get("eventId")), saved_at=r["saved_at"],
                             history=False, commit=False)
        con.execute("DELETE FROM blobs WHERE kind='event'")
    _clear_wrong_team_stats(con)
    con.commit()
    # older versions stored every price at every import; drop the repeats once
    if not con.execute("SELECT 1 FROM blobs WHERE key='history_pruned'").fetchone():
        from . import store
        store.prune_history(con)
        con.execute("INSERT OR REPLACE INTO blobs VALUES('history_pruned','meta',0,0,'','true')")
        con.commit()


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def close_db(_exc=None):
    con = g.pop("db", None)
    if con is not None:
        con.close()


def _clear_wrong_team_stats(con):
    """Once per database. Up to v51 team stats were asked for with the wrong team number (see parser._team_number), away
    results were read from the home side, and basketball side bets were priced as total points. The stats cannot be told
    apart from good ones, so they go; the next stats fetch brings them back. Games, codes, bets and results stay."""
    if con.execute("SELECT 1 FROM blobs WHERE key='fix_team_numbers'").fetchone():
        return
    for r in con.execute("SELECT key, body FROM blobs WHERE key LIKE 'sr_match:%'").fetchall():
        try:
            b = json.loads(r["body"])
            for side in ("home", "away"):
                b[side]["team_id"] = int(b[side]["uid"])
            con.execute("UPDATE blobs SET body=? WHERE key=?", (json.dumps(b), r["key"]))
        except (ValueError, KeyError, TypeError):
            con.execute("DELETE FROM blobs WHERE key=?", (r["key"],))
    for t in ("team_form_cache", "h2h_cache", "team_lineup_cache", "team_discipline_scoring", "season_team_stats"):
        con.execute(f"DELETE FROM {t}")
    con.execute("DELETE FROM league_standings WHERE sport_id='sr:sport:2'")
    con.execute("DELETE FROM priced_at WHERE event_id IN (SELECT event_id FROM events WHERE sport_id='sr:sport:2')")
    con.execute("INSERT INTO blobs(key, kind, saved_at, body) VALUES('fix_team_numbers', 'meta', strftime('%s','now'), '{}')")
