"""Tests for SportyBet-native Reasoning & Better-Odds Engine and route integrations."""
import json
import time

from app.analysis import features, markets, reasoning
from app.db import get_db
from conftest import future, make_league, upload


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
        {"date_iso": "2025-10-01", "home": "Arsenal", "away": "Leeds United", "gf": 3, "ga": 1, "winner": "home"},
        {"date_iso": "2025-04-01", "home": "Leeds United", "away": "Arsenal", "gf": 1, "ga": 4, "winner": "away"},
        {"date_iso": "2024-11-01", "home": "Arsenal", "away": "Leeds United", "gf": 2, "ga": 1, "winner": "home"},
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

    # Value Singles with reasoned ranking
    r_singles = client.get("/leagues/singles?by=reasoned")
    assert r_singles.status_code == 200
    s_html = r_singles.get_data(as_text=True)
    assert "Reasoned Edge" in s_html
    assert "EV" in s_html

    # Parlay Builder
    r_parlay = client.get("/leagues/parlay?strat=target")
    assert r_parlay.status_code == 200
    p_html = r_parlay.get_data(as_text=True)
    assert "Custom Parlay Builder" in p_html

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
    r_singles = client.get("/leagues/singles")
    assert r_singles.status_code == 200
    s_html = r_singles.get_data(as_text=True)
    assert s_html.count("Arsenal v Leeds United") == 1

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

