"""Tests for SportyBet-native Reasoning & Better-Odds Engine and route integrations."""
import json
import time

from app.analysis import features, markets, reasoning
from app.db import get_db
from conftest import future, make_league, upload


def _days_ago(n):
    """Meetings older than two years do not count, so the dates here move with today."""
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() - n * 86400))


def _seed_sportradar_stats(con):
    now = int(time.time())
    arsenal_recent = [
        {"match_id": 1, "date_iso": "2026-12-01", "home": "Arsenal", "away": "Team X", "is_home": True, "gf": 3, "ga": 0, "result": "W", "tournament": "PL", "is_friendly": False},
        {"match_id": 2, "date_iso": "2026-12-04", "home": "Team Y", "away": "Arsenal", "is_home": False, "gf": 2, "ga": 1, "result": "W", "tournament": "PL", "is_friendly": False},
        {"match_id": 3, "date_iso": "2026-12-07", "home": "Arsenal", "away": "Team Z", "is_home": True, "gf": 2, "ga": 1, "result": "W", "tournament": "PL", "is_friendly": False},
        {"match_id": 4, "date_iso": "2026-12-09", "home": "Team W", "away": "Arsenal", "is_home": False, "gf": 3, "ga": 1, "result": "W", "tournament": "PL", "is_friendly": False},
    ]
    leeds_recent = [
        {"match_id": 5, "date_iso": "2026-12-01", "home": "Leeds United", "away": "Team X", "is_home": True, "gf": 1, "ga": 2, "result": "L", "tournament": "PL", "is_friendly": False},
        {"match_id": 6, "date_iso": "2026-12-04", "home": "Team Y", "away": "Leeds United", "is_home": False, "gf": 0, "ga": 2, "result": "L", "tournament": "PL", "is_friendly": False},
        {"match_id": 7, "date_iso": "2026-12-07", "home": "Leeds United", "away": "Team Z", "is_home": True, "gf": 1, "ga": 3, "result": "L", "tournament": "PL", "is_friendly": False},
        {"match_id": 8, "date_iso": "2026-12-09", "home": "Team W", "away": "Leeds United", "is_home": False, "gf": 1, "ga": 2, "result": "L", "tournament": "PL", "is_friendly": False},
    ]
    con.execute(
        "INSERT OR REPLACE INTO team_form_cache (team_id, team_name, fetched_at, form_3, form_5, form_7, recent_json, sport_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (42, "Arsenal", now, 1.25, 1.22, 1.18, json.dumps(arsenal_recent), "sr:sport:1"),
    )
    con.execute(
        "INSERT OR REPLACE INTO team_form_cache (team_id, team_name, fetched_at, form_3, form_5, form_7, recent_json, sport_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (34, "Leeds United", now, 0.78, 0.80, 0.82, json.dumps(leeds_recent), "sr:sport:1"),
    )
    con.execute(
        """INSERT OR REPLACE INTO league_standings
           (tournament_id, team_name, fetched_at, pos, played, points, gf, ga,
            pos_home, played_home, gf_home, ga_home, points_home,
            pos_away, played_away, gf_away, ga_away, points_away, sport_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ("100", "Arsenal", now, 1, 16, 40, 38, 12, 1, 8, 22, 5, 22, 2, 8, 16, 7, 18, "sr:sport:1"),
    )
    con.execute(
        """INSERT OR REPLACE INTO league_standings
           (tournament_id, team_name, fetched_at, pos, played, points, gf, ga,
            pos_home, played_home, gf_home, ga_home, points_home,
            pos_away, played_away, gf_away, ga_away, points_away, sport_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ("100", "Leeds United", now, 18, 16, 12, 14, 34, 17, 8, 9, 14, 9, 19, 8, 5, 20, 3, "sr:sport:1"),
    )
    h2h = [
        {"date_iso": _days_ago(90), "home": "Arsenal", "away": "Leeds United", "gf": 3, "ga": 1, "winner": "home"},
        {"date_iso": _days_ago(270), "home": "Leeds United", "away": "Arsenal", "gf": 1, "ga": 4, "winner": "away"},
        {"date_iso": _days_ago(450), "home": "Arsenal", "away": "Leeds United", "gf": 2, "ga": 1, "winner": "home"},
    ]
    con.execute(
        "INSERT OR REPLACE INTO h2h_cache (pair_key, fetched_at, matches_json, sport_id) VALUES (?, ?, ?, ?)",
        ("42_34", now, json.dumps(h2h), "sr:sport:1"),
    )
    con.commit()


def test_enriched_sportradar_features(app):
    with app.app_context():
        con = get_db()
        _seed_sportradar_stats(con)
        ctx = features.sportradar_match_context(con, "Arsenal", "Leeds United", sport_id="sr:sport:1")
        assert ctx["home"]["found"] is True
        assert ctx["home"]["avg_gf"] == 2.5
        assert ctx["home"]["avg_ga"] == 0.75
        assert ctx["home"]["o25_rate"] == 1.0
        assert ctx["home"]["btts_rate"] == 0.75
        assert ctx["away"]["avg_gf"] == 0.75
        assert ctx["h2h_summary"]["home_wins"] == 3
        assert ctx["h2h_rates"]["avg_goals"] is not None
        assert ctx["h2h_rates"]["avg_goals"] > 3.0


def test_reasoning_without_and_with_stats(app, arsenal):
    priced = markets.priced_all(arsenal)
    # 1. Purely SportyBet odds (zero Sportradar stats)
    res_no_stats = reasoning.reason_match(priced, sr_ctx=None, event_id=arsenal["eventId"])
    assert res_no_stats["ctx"]["evidence_depth"] == 0.0
    assert res_no_stats["ctx"]["mkt_fit"] is not None
    assert res_no_stats["ctx"]["reasoned_fit"] is not None
    assert len(res_no_stats["top_picks"]) > 0

    # 2. With Sportradar stats pulled from SportyBet
    with app.app_context():
        con = get_db()
        _seed_sportradar_stats(con)
        sr_ctx = features.sportradar_match_context(con, "Arsenal", "Leeds United", sport_id="sr:sport:1")
    res_with_stats = reasoning.reason_match(priced, sr_ctx=sr_ctx, event_id=arsenal["eventId"])
    assert res_with_stats["ctx"]["evidence_depth"] == 1.0
    assert res_with_stats["ctx"]["stat_fit"] is not None
    assert res_with_stats["ctx"]["stat_fit"]["lh"] > res_with_stats["ctx"]["stat_fit"]["la"]
    home_r = res_with_stats["by_label"]["1X2: Home"]
    assert home_r["fair_odds"] is not None
    assert len(home_r["pros"]) >= 1


def test_reasoning_flags_trap_and_finds_better_alt(arsenal):
    priced = markets.priced_all(arsenal)
    # Force an anti-steam drift on one pick and verify AVOID verdict
    res = reasoning.reason_match(priced, steam_map={"1X2: Home": 5.5}, event_id=arsenal["eventId"])
    assert res["by_label"]["1X2: Home"]["verdict"] == "AVOID"
    assert any("Anti-steam" in c for c in res["by_label"]["1X2: Home"]["cons"])

    # Check that at least some picks surface a Safer Value or Better Odds alternative
    alts = [r["better_alt"] for r in res["by_label"].values() if r.get("better_alt")]
    assert len(alts) >= 1
    for alt in alts:
        assert alt["kind"] in ("Safer Value", "Better Odds")
        assert alt["odds"] >= 1.10


def test_reasoning_integrated_in_routes(client, app, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    with app.app_context():
        _seed_sportradar_stats(get_db())

    # Game detail
    r_game = client.get(f"/games/{ev['eventId']}?pick=1X2:%20Home")
    assert r_game.status_code == 200
    g_html = r_game.get_data(as_text=True)
    assert "SportyBet Reasoning" in g_html
    assert "Reasoned EV" in g_html
    assert "Stats Model xG" in g_html

    # Picks, best value first
    r_singles = client.get("/quick")
    assert r_singles.status_code == 200
    s_html = r_singles.get_data(as_text=True)
    assert "Best value" in s_html and "<span>Edge</span>" in s_html

    # Parlay Builder
    r_parlay = client.get("/leagues/parlay?strat=target")
    assert r_parlay.status_code == 302 and "/build" in r_parlay.headers["Location"]

    # Models page without CSVs still shows SportyBet-Native Reasoned Picks
    r_models = client.get("/models/")
    assert r_models.status_code == 200
    m_html = r_models.get_data(as_text=True)
    assert "SportyBet-Native Reasoned Picks" in m_html
    assert "Arsenal v Leeds United" in m_html


def test_no_duplicate_games_and_unified_preselection(client, app, arsenal):
    """Same match must never appear twice with different odds in Singles or Models."""
    ev1 = future(arsenal)
    # Create a mirrored copy with a different eventId but identical matchup & kickoff
    ev2 = {**ev1, "eventId": "sr:match:72221999"}
    upload(client, json.dumps(make_league([ev1, ev2])))
    with app.app_context():
        _seed_sportradar_stats(get_db())

    # Default Singles (by=reasoned) runs full analysis on all candidates first, then emits 1 row per match
    r_singles = client.get("/quick")
    assert r_singles.status_code == 200
    s_html = r_singles.get_data(as_text=True)
    assert s_html.count('<article class="pick') == 1

    # Models page emits at most 1 row for the match across its tables
    r_models = client.get("/models/")
    assert r_models.status_code == 200
    m_html = r_models.get_data(as_text=True)
    assert m_html.count("Arsenal v Leeds United") == 1


def test_reasoning_not_biased_to_short_odds():
    """Higher-EV medium/high odds picks must outscore 0%-EV 1.15 picks, and interleave_by_zone balances zones."""
    ctx = {
        "sport_id": "sr:sport:1", "is_bb": False,
        "mkt_fit": None, "stat_fit": None, "reasoned_fit": None,
        "devig": {}, "evidence_depth": 0.5, "sr_ctx": {}, "inversions": [],
    }
    short_pick = {"odds": 1.15, "prob": 0.835, "ret": 0.96, "cond": False}  # ~0% EV
    value_pick = {"odds": 2.10, "prob": 0.500, "ret": 0.96, "cond": False}  # +5% EV (via devig/reasoned)
    ctx["devig"] = {"1X2: Away": 0.50}

    r_short = reasoning.reason_pick("Total: Over 0.5", short_pick, ctx)
    r_value = reasoning.reason_pick("1X2: Away", value_pick, ctx)
    assert r_value["reasoned_score"] > r_short["reasoned_score"]

    rows = [
        {"event_id": "1", "odds": 1.25, "zone": "low", "score": 10},
        {"event_id": "2", "odds": 1.30, "zone": "low", "score": 9},
        {"event_id": "3", "odds": 1.75, "zone": "medium", "score": 8},
        {"event_id": "4", "odds": 2.40, "zone": "high", "score": 7},
    ]
    mixed = reasoning.interleave_by_zone(rows)
    assert [r["zone"] for r in mixed[:3]] == ["low", "medium", "high"]


def test_blowout_mismatch_blocks_deep_underdog_handicap_and_favors_attacker():
    """Barcelona vs Malaga mismatch: must flag Away (+5) / (0:5) as AVOID and favor dominant attacker."""
    from app.analysis import poisson

    priced = {
        "1X2: Home": {"odds": 1.08, "prob": 0.89, "ret": 0.961, "family": "goals", "mid": "1", "spec": "", "oid": "1", "push": 0},
        "1X2: Draw": {"odds": 10.5, "prob": 0.09, "ret": 0.945, "family": "goals", "mid": "1", "spec": "", "oid": "2", "push": 0},
        "1X2: Away": {"odds": 22.0, "prob": 0.04, "ret": 0.880, "family": "goals", "mid": "1", "spec": "", "oid": "3", "push": 0},
        "Total: Over 2.5": {"odds": 1.22, "prob": 0.79, "ret": 0.964, "family": "goals", "mid": "18", "spec": "total=2.5", "oid": "12", "push": 0},
        "Total: Under 2.5": {"odds": 4.10, "prob": 0.23, "ret": 0.943, "family": "goals", "mid": "18", "spec": "total=2.5", "oid": "13", "push": 0},
        "Total: Over 3.5": {"odds": 1.62, "prob": 0.60, "ret": 0.972, "family": "goals", "mid": "18", "spec": "total=3.5", "oid": "12", "push": 0},
        "Total: Under 3.5": {"odds": 2.25, "prob": 0.42, "ret": 0.945, "family": "goals", "mid": "18", "spec": "total=3.5", "oid": "13", "push": 0},
        "Total: Over 4.5": {"odds": 2.40, "prob": 0.40, "ret": 0.960, "family": "goals", "mid": "18", "spec": "total=4.5", "oid": "12", "push": 0},
        "Total: Under 4.5": {"odds": 1.54, "prob": 0.62, "ret": 0.955, "family": "goals", "mid": "18", "spec": "total=4.5", "oid": "13", "push": 0},
        "Home Total: Over 2.5": {"odds": 1.48, "prob": 0.65, "ret": 0.962, "family": "goals", "mid": "19", "spec": "total=2.5", "oid": "12", "push": 0},
        "Asian Handicap: Home (-2.5)": {"odds": 1.78, "prob": 0.54, "ret": 0.961, "family": "goals", "mid": "16", "spec": "hcp=-2.5", "oid": "1", "push": 0},
        "Asian Handicap: Away (+5)": {"odds": 1.18, "prob": 0.81, "ret": 0.956, "family": "goals", "mid": "16", "spec": "hcp=5", "oid": "2", "push": 0},
        "Handicap: Away (0:5)": {"odds": 1.22, "prob": 0.78, "ret": 0.952, "family": "goals", "mid": "14", "spec": "hcp=0:5", "oid": "3", "push": 0},
    }
    sr_ctx = {
        "home": {
            "found": True, "form_5": 1.26, "n_recent": 8, "avg_gf": 3.25, "avg_ga": 0.60,
            "home_n": 5, "home_avg_gf": 3.40, "home_avg_ga": 0.40, "o25_rate": 0.90, "btts_rate": 0.45,
            "standing": {"pos": 1, "pos_home": 1, "played_home": 8, "gf_home": 27, "ga_home": 4},
        },
        "away": {
            "found": True, "form_5": 0.76, "n_recent": 8, "avg_gf": 0.65, "avg_ga": 2.40,
            "away_n": 5, "away_avg_gf": 0.40, "away_avg_ga": 2.60, "o25_rate": 0.75, "btts_rate": 0.35,
            "standing": {"pos": 19, "pos_away": 19, "played_away": 8, "gf_away": 4, "ga_away": 21},
        },
        "h2h_summary": {"home_wins": 4, "draws": 0, "away_wins": 0, "total": 4},
        "h2h_rates": {"avg_goals": 4.25, "o25_rate": 1.0, "btts_rate": 0.25},
    }

    fit = poisson.fit_event([{"label": k, "odds": v["odds"], "prob": v["prob"]} for k, v in priced.items()])
    assert fit["lh"] >= 3.0

    res = reasoning.reason_match(priced, sr_ctx=sr_ctx, event_id="sr:match:barca_malaga")
    assert res["ctx"]["dominance"]["is_heavy_fav"] is True
    assert res["ctx"]["dominance"]["fav_side"] == "home"

    ah_away5 = res["by_label"]["Asian Handicap: Away (+5)"]
    eh_away5 = res["by_label"]["Handicap: Away (0:5)"]
    assert ah_away5["verdict"] == "AVOID"
    assert eh_away5["verdict"] == "AVOID"
    assert any("Blowout risk" in c for c in ah_away5["cons"])

    top_labels = {r["label"] for r in res["top_picks"]}
    assert "Asian Handicap: Away (+5)" not in top_labels
    assert "Handicap: Away (0:5)" not in top_labels

    # High-scoring favorite picks score above underdog handicap traps
    assert res["by_label"]["Home Total: Over 2.5"]["reasoned_score"] > ah_away5["reasoned_score"]
    assert res["by_label"]["Asian Handicap: Home (-2.5)"]["reasoned_score"] > ah_away5["reasoned_score"]


def test_fuzzy_club_name_lookup_avoids_generic_word_collisions(tmp_path):
    """'Real Madrid' must never collide with 'Real Betis' via generic token LIKE matches."""
    from app.db import connect
    from app.analysis import features

    con = connect(str(tmp_path / "names.db"))
    con.execute(
        """INSERT INTO team_form_cache(team_id, team_name, sport_id, fetched_at, form_5, recent_json)
           VALUES(101, 'Real Betis', 'sr:sport:1', 9999999999, 0.92, '[]')"""
    )
    con.execute(
        """INSERT INTO league_standings(tournament_id, team_name, sport_id, pos, played, fetched_at)
           VALUES('sr:tournament:8', 'Real Betis', 'sr:sport:1', 7, 20, 9999999999)"""
    )
    con.commit()

    # Wrong club must NOT match Real Betis
    assert features.sportradar_form(con, "Real Madrid", sport_id="sr:sport:1")["found"] is False
    assert features.league_standing_row(con, "Real Madrid", sport_id="sr:sport:1") is None

    # Adding Real Madrid CF resolves strictly to Real Madrid CF
    con.execute(
        """INSERT INTO team_form_cache(team_id, team_name, sport_id, fetched_at, form_5, recent_json)
           VALUES(102, 'Real Madrid CF', 'sr:sport:1', 9999999999, 1.24, '[]')"""
    )
    con.commit()
    rm = features.sportradar_form(con, "Real Madrid", sport_id="sr:sport:1")
    assert rm["found"] is True
    assert rm["team_id"] == 102
    con.close()


def test_cross_tier_cup_fixture_dampens_inflated_lower_division_stats():
    """Lower-tier cup underdog with inflated domestic goals shouldn't override heavy top-flight odds."""
    priced = {
        "1X2: Home": {"odds": 1.22, "prob": 0.78, "ret": 0.952, "family": "goals"},
        "1X2: Draw": {"odds": 6.20, "prob": 0.15, "ret": 0.930, "family": "goals"},
        "1X2: Away": {"odds": 11.5, "prob": 0.08, "ret": 0.920, "family": "goals"},
        "Total: Over 2.5": {"odds": 1.50, "prob": 0.64, "ret": 0.960, "family": "goals"},
        "Total: Under 2.5": {"odds": 2.45, "prob": 0.38, "ret": 0.931, "family": "goals"},
    }
    sr_ctx = {
        "home": {
            "found": True, "form_5": 1.05, "n_recent": 8, "avg_gf": 1.7, "avg_ga": 1.1,
            "standing": {"tournament_id": "sr:tournament:8", "pos": 4, "played_home": 8, "gf_home": 14, "ga_home": 8},
        },
        "away": {
            "found": True, "form_5": 1.28, "n_recent": 8, "avg_gf": 2.6, "avg_ga": 0.7,
            "standing": {"tournament_id": "sr:tournament:55", "pos": 1, "played_away": 8, "gf_away": 20, "ga_away": 5},
        },
    }
    res = reasoning.reason_match(priced, sr_ctx=sr_ctx, tournament="Copa del Rey")
    assert res["ctx"]["cross_tier"] is True
    # Heavy top-flight favorite remains favorite despite 3rd-tier raw scoring stats
    assert res["ctx"]["reasoned_fit"]["lh"] > res["ctx"]["reasoned_fit"]["la"]


def test_basketball_reasoning_stat_fit_pace_sigma_and_blowout_spread_guard():
    """Basketball reasoning uses Sportradar stats, scales EuroLeague pace sigma, and blocks deep underdog spreads."""
    from app.analysis import basketball_model

    # Low-pace EuroLeague single-total anchor scales sigma down vs NBA 17.5 default
    euro_fit = basketball_model.fit_event([
        {"label": "Total (incl. OT): Over 158.5", "odds": 1.90, "prob": 0.50},
        {"label": "Total (incl. OT): Under 158.5", "odds": 1.90, "prob": 0.50},
    ])
    assert euro_fit["sigma_total"] < basketball_model.DEFAULT_SIGMA_TOTAL

    priced = {
        "Winner (incl. OT): Home": {"odds": 1.12, "prob": 0.86, "ret": 0.963, "family": "lines"},
        "Winner (incl. OT): Away": {"odds": 6.20, "prob": 0.15, "ret": 0.930, "family": "lines"},
        "Handicap (incl. OT): Home (-11.5)": {"odds": 1.90, "prob": 0.50, "ret": 0.950, "family": "lines"},
        "Handicap (incl. OT): Away (+11.5)": {"odds": 1.90, "prob": 0.50, "ret": 0.950, "family": "lines"},
        "Handicap (incl. OT): Away (+14.5)": {"odds": 1.48, "prob": 0.65, "ret": 0.962, "family": "lines"},
        "Total (incl. OT): Over 220.5": {"odds": 1.90, "prob": 0.50, "ret": 0.950, "family": "totals"},
        "Total (incl. OT): Under 220.5": {"odds": 1.90, "prob": 0.50, "ret": 0.950, "family": "totals"},
    }
    sr_ctx = {
        "home": {"found": True, "n_recent": 8, "avg_gf": 119.0, "avg_ga": 107.0, "form_5": 1.22,
                 "standing": {"pos": 1, "played": 20, "gd": 210}},
        "away": {"found": True, "n_recent": 8, "avg_gf": 104.0, "avg_ga": 116.0, "form_5": 0.80,
                 "standing": {"pos": 14, "played": 20, "gd": -190}},
    }
    res = reasoning.reason_match(priced, sr_ctx=sr_ctx, sport_id="sr:sport:2")
    assert res["ctx"]["stat_fit"] is not None
    assert res["ctx"]["dominance"]["is_heavy_fav"] is True
    assert res["by_label"]["Handicap (incl. OT): Away (+14.5)"]["verdict"] == "AVOID"
    assert res["by_label"]["Winner (incl. OT): Home"]["reasoned_score"] > res["by_label"]["Handicap (incl. OT): Away (+14.5)"]["reasoned_score"]


def test_cure_code_swaps_avoid_blowout_leg():
    """Code surgeon replaces AVOID blowout traps even when their raw return >= 0.92."""
    from app.analysis import codes

    priced = {
        "1X2: Home": {"odds": 1.12, "prob": 0.86, "ret": 0.963, "mid": "1", "spec": "", "oid": "1", "push": 0},
        "1X2: Draw": {"odds": 8.50, "prob": 0.11, "ret": 0.935, "mid": "1", "spec": "", "oid": "2", "push": 0},
        "1X2: Away": {"odds": 16.0, "prob": 0.05, "ret": 0.800, "mid": "1", "spec": "", "oid": "3", "push": 0},
        "Total: Over 2.5": {"odds": 1.32, "prob": 0.72, "ret": 0.950, "mid": "18", "spec": "total=2.5", "oid": "12", "push": 0},
        "Total: Under 2.5": {"odds": 3.10, "prob": 0.30, "ret": 0.930, "mid": "18", "spec": "total=2.5", "oid": "13", "push": 0},
        "Total: Over 3.5": {"odds": 1.80, "prob": 0.53, "ret": 0.954, "mid": "18", "spec": "total=3.5", "oid": "12", "push": 0},
        "Total: Under 3.5": {"odds": 1.95, "prob": 0.49, "ret": 0.955, "mid": "18", "spec": "total=3.5", "oid": "13", "push": 0},
        "Asian Handicap: Away (+5)": {"odds": 1.18, "prob": 0.81, "ret": 0.956, "mid": "16", "spec": "hcp=5", "oid": "2", "push": 0},
    }
    ev = {
        "eventId": "sr:match:cure1",
        "sport": {"id": "sr:sport:1"},
        "estimateStartTime": 9999999999999,
        "homeTeamName": "Barcelona",
        "awayTeamName": "Malaga",
        "markets": [],
    }
    legs = [{
        "event_id": "sr:match:cure1", "match": "Barcelona v Malaga", "league": "LaLiga",
        "market": "Asian Handicap", "pick": "Away (+5)", "label": "Asian Handicap: Away (+5)",
        "odds": 1.18, "prob": 0.81, "ret": 0.956, "market_id": "16", "specifier": "hcp=5", "outcome_id": "2",
    }]
    contexts = [{"has_data": False, "safer": []}]

    orig_pick_fn = codes._all_game_picks
    try:
        codes._all_game_picks = lambda _ev, _sid=None: priced
        res = codes.cure_code(legs, contexts, lambda _e, _f=None: priced, get_event=lambda _eid: ev, min_odds=1.10, target_grade="B")
        assert res["n_swapped"] == 1
        assert res["legs"][0]["label"] != "Asian Handicap: Away (+5)"
    finally:
        codes._all_game_picks = orig_pick_fn


def test_usual_lineup_parser_bridge_and_reasoning(app, client):
    """stats_team_usuallineup/{team_id}/{season_id} parses, imports, auto-queues in bridge, and boosts XI edges."""
    from app.db import get_db
    from app.analysis import features
    from app.routes.bridge import _sr_add_for_event
    from app.sources.sportradar import parser as sr_parser

    lineup_payload = {
        "queryUrl": "stats_team_usuallineup/60/140756",
        "doc": [{
            "event": "stats_team_usuallineup",
            "data": {
                "formation": "4-2-3-1",
                "players": [
                    {"_id": 1, "name": "Keeper", "primaryposition": {"_type": "G", "_sportid": 1}, "marketvalue": 9000000, "minutesplayed": 450, "shirtnumber": "1", "position": {"name": "Goalie", "matchpos": "G"}},
                    {"_id": 2, "name": "Forward", "primaryposition": {"_type": "F", "_sportid": 1}, "marketvalue": 51000000, "minutesplayed": 420, "shirtnumber": "9", "position": {"name": "Forward", "matchpos": "F"}},
                ] * 5 + [
                    {"_id": 11, "name": "Mid", "primaryposition": {"_type": "M", "_sportid": 1}, "marketvalue": 20000000, "minutesplayed": 410, "shirtnumber": "10", "position": {"name": "Midfielder", "matchpos": "M"}},
                ],
            },
        }],
    }
    assert sr_parser.classify(lineup_payload) == "usual_lineup"
    parsed = sr_parser.parse_usual_lineup(lineup_payload)
    assert parsed["team_id"] == 60
    assert parsed["season_id"] == "140756"
    assert parsed["formation"] == "4-2-3-1"
    assert parsed["n_starters"] == 11
    assert parsed["total_market_value"] == 320000000.0

    with app.app_context():
        con = get_db()
        con.execute(
            "INSERT INTO team_form_cache (team_id, team_name, fetched_at, form_5, recent_json) VALUES (?, ?, ?, ?, ?)",
            (60, "Bournemouth", 9999999999, 1.15, json.dumps([{"result": "W", "gf": 2, "ga": 1, "is_friendly": False}])),
        )
        con.commit()

        from conftest import upload
        msg = upload(client, json.dumps(lineup_payload))
        assert "4-2-3-1" in msg and "11 starters" in msg

        ctx = features.sportradar_match_context(con, "Bournemouth", "UnknownAway")
        ul = ctx["home"]["usual_lineup"]
        assert ul is not None
        assert ul["formation"] == "4-2-3-1"
        assert ul["total_market_value_m"] == 320.0

        # Bridge queues stats_team_usuallineup when match_stats arrives and lineup cache is missing
        ms_payload = {
            "queryUrl": "stats_match_stats/888001",
            "doc": [{
                "event": "stats_match_stats",
                "data": {"match": {"_id": 888001, "_sid": 1, "_seasonid": 140756, "teams": {
                    "home": {"_id": 60, "name": "Bournemouth", "mediumname": "AFC Bournemouth"},
                    "away": {"_id": 99, "name": "Other FC", "mediumname": "Other FC"},
                }}},
            }],
        }
        q = _sr_add_for_event(con, json.dumps(ms_payload), {"requests": []})
        urls = [r["url"] for r in q]
        assert any(u.endswith("/stats_team_usuallineup/99/140756") for u in urls)
        assert not any(u.endswith("/stats_team_usuallineup/60/140756") for u in urls)  # already cached

    # Reasoning applies usual_lineup XI quality boost and rotation check
    priced = {
        "1X2: Home": {"odds": 1.45, "prob": 0.65, "ret": 0.942, "family": "goals"},
        "1X2: Draw": {"odds": 4.40, "prob": 0.21, "ret": 0.924, "family": "goals"},
        "1X2: Away": {"odds": 7.00, "prob": 0.14, "ret": 0.980, "family": "goals"},
        "Total: Over 2.5": {"odds": 1.65, "prob": 0.58, "ret": 0.957, "family": "goals"},
        "Total: Under 2.5": {"odds": 2.15, "prob": 0.44, "ret": 0.946, "family": "goals"},
    }
    sr_ctx = {
        "home": {"found": True, "n_recent": 6, "avg_gf": 1.8, "avg_ga": 1.0, "form_5": 1.12,
                 "usual_lineup": {"formation": "4-2-3-1", "n_starters": 11, "avg_minutes": 420.0, "total_market_value_m": 320.0}},
        "away": {"found": True, "n_recent": 6, "avg_gf": 1.1, "avg_ga": 1.5, "form_5": 0.90,
                 "usual_lineup": {"formation": "5-4-1", "n_starters": 11, "avg_minutes": 180.0, "total_market_value_m": 45.0}},
    }
    res = reasoning.reason_match(priced, sr_ctx=sr_ctx)
    assert res["ctx"]["dominance"]["fav_xi_m"] == 320.0
    assert any("Usual XI quality edge" in p for p in res["by_label"]["1X2: Home"]["pros"])
    assert any("rotated/unsettled" in c for c in res["by_label"]["1X2: Away"]["cons"])



