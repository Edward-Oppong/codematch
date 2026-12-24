"""Tests for CodeMatch 3.0 audit upgrades: freshness gate, adj_ev, dynamic home_adv,
SoT blending, backtest ECE/CI/OU2.5/breakdowns, acca objectives, ESPN & SportyBet sync."""
import datetime

from app.analysis import acca, backtest, dc_model, elo, value
from app.db import get_db
from app.sources.espn import importer as espn_imp
from app.sources.football_data import importer as fd_imp


def test_value_stale_odds_and_adj_ev():
    fresh = value.evaluate_selection(0.55, 2.10, market_prob=0.47, sample_n=25, odds_age_hours=2.0)
    assert fresh is not None
    assert fresh["is_stale"] is False
    assert fresh["is_value"] is True
    assert fresh["kelly_frac"] > 0

    stale = value.evaluate_selection(0.55, 2.10, market_prob=0.47, sample_n=25, odds_age_hours=30.0)
    assert stale is not None
    assert stale["is_stale"] is True
    assert stale["is_value"] is False
    assert stale["kelly_frac"] == 0.0
    assert stale["adj_ev"] == 0.0

    low_n = value.evaluate_selection(0.55, 2.10, market_prob=0.47, sample_n=5, odds_age_hours=1.0)
    assert fresh["adj_ev"] > low_n["adj_ev"]


def test_elo_home_adv_and_dc_sot_and_rest(app):
    with app.app_context():
        con = get_db()
        rows = []
        base = datetime.date(2024, 8, 1)
        for i in range(40):
            d = (base + datetime.timedelta(days=i * 3)).isoformat()
            rows.append((
                "football-data", "E0", "2425", d, f"Team{i % 6}", f"Team{(i + 1) % 6}",
                2, 0 if i % 2 == 0 else 1, 14, 7, 6, 3,
                2.0, 3.4, 3.8, 1.9, 1.9, 2.0, 3.4, 3.8,
            ))
        con.executemany(
            """INSERT INTO historical_matches(
                   source, league_code, season, match_date, home_team, away_team,
                   fthg, ftag, hs, as_, hst, ast,
                   odds_h, odds_d, odds_a, odds_o25, odds_u25, close_h, close_d, close_a
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        con.commit()

        h_adv = elo.estimate_home_adv(con, "E0")
        assert 30.0 <= h_adv <= 110.0

        m = dc_model.fit_league_model(con, "E0", "2025-01-01", use_sot=True)
        assert m is not None
        p_fresh = dc_model.predict_label(m, "Team0", "Team1", "Total: Over 2.5", con=con, home_rest=7, away_rest=7)
        p_tired = dc_model.predict_label(m, "Team0", "Team1", "Total: Over 2.5", con=con, home_rest=2, away_rest=7)
        assert p_fresh is not None and p_tired is not None
        assert p_tired < p_fresh

        rep = backtest.run_backtest(con, "E0", warmup=15, min_ev=0.01)
        assert rep["n_eval"] == 25
        assert rep["ece"] is not None
        assert rep["ou25_n_eval"] == 25
        assert isinstance(rep["by_season"], list)
        assert isinstance(rep["by_odds_range"], list)


def test_acca_objectives_and_refusal():
    cands = [
        {"event_id": "e1", "league_code": "E0", "match_date": "2025-02-01", "odds": 1.60, "model_prob": 0.68},
        {"event_id": "e2", "league_code": "E0", "match_date": "2025-02-01", "odds": 1.70, "model_prob": 0.63},
        {"event_id": "e3", "league_code": "D1", "match_date": "2025-02-02", "odds": 1.90, "model_prob": 0.56},
        {"event_id": "e4", "league_code": "I1", "match_date": "2025-02-03", "odds": 1.80, "model_prob": 0.59},
    ]
    res_ra = acca.build_ev_acca(cands, max_legs=3, objective="risk_adjusted")
    assert res_ra["summary"]["objective"] == "risk_adjusted"
    assert res_ra["summary"]["prob_basis"] == "independent_estimate"

    res_mc = acca.build_ev_acca(cands, max_legs=3, objective="min_correlation")
    assert len({l["league_code"] for l in res_mc["legs"]}) == len(res_mc["legs"])

    res_fail = acca.build_ev_acca(cands, max_legs=3, target_odds=100.0)
    assert res_fail["legs"] == []
    assert "cannot reach target odds" in res_fail["reason"]


def test_espn_parse_and_sportybet_sync(app):
    sample_espn = {
        "events": [{
            "date": "2025-02-10T15:00Z",
            "competitions": [{
                "status": {"type": {"completed": True}},
                "competitors": [
                    {
                        "homeAway": "home", "score": "2",
                        "team": {"shortDisplayName": "Arsenal"},
                        "statistics": [
                            {"name": "totalShots", "displayValue": "15"},
                            {"name": "shotsOnTarget", "displayValue": "6"},
                            {"name": "wonCorners", "displayValue": "7"},
                        ],
                    },
                    {
                        "homeAway": "away", "score": "1",
                        "team": {"shortDisplayName": "Chelsea"},
                        "statistics": [
                            {"name": "totalShots", "displayValue": "9"},
                            {"name": "shotsOnTarget", "displayValue": "3"},
                            {"name": "wonCorners", "displayValue": "4"},
                        ],
                    },
                ],
            }],
        }]
    }
    parsed = espn_imp.parse_scoreboard_json(sample_espn, "E0", "2425")
    assert len(parsed) == 1
    assert parsed[0]["hst"] == 6 and parsed[0]["hc"] == 7

    with app.app_context():
        con = get_db()
        con.execute(
            """INSERT INTO events(event_id, home, away, tournament, start_ms)
               VALUES ('sr:match:1', 'Arsenal', 'Chelsea', 'Premier League', 1739199600000)"""
        )
        con.execute(
            """INSERT INTO results(event_id, h1, a1, h2, a2, saved_at)
               VALUES ('sr:match:1', 1, 0, 1, 1, 1739206800)"""
        )
        con.commit()
        n = fd_imp.sync_settled_events(con)
        assert n == 1
        row = con.execute("SELECT * FROM historical_matches WHERE source='sportybet'").fetchone()
        assert row is not None and row["league_code"] == "E0" and row["fthg"] == 2
