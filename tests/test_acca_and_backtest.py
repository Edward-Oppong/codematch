"""Tests for CodeMatch 3.0 Phase 4 & 5 — Correlation-Aware Acca & Chronological Backtester."""
import pytest

from app import db
from app.analysis import acca, backtest
from app.sources.football_data import importer


def test_same_match_contradiction_and_dc_correlation():
    # Contradiction via bitmask (1X2: Home and 1X2: Away)
    p_contra, how = acca.same_match_joint_prob([
        {"event_id": "m1", "match": "Arsenal v Chelsea", "market_id": "1", "pick": "Home", "label": "1X2: Home", "model_prob": 0.50},
        {"event_id": "m1", "match": "Arsenal v Chelsea", "market_id": "1", "pick": "Away", "label": "1X2: Away", "model_prob": 0.25},
    ])
    assert p_contra == 0.0
    assert how == "contradiction"

    # Correlated same-match picks via Dixon-Coles matrix (Home & Over 1.5)
    # Independent product would be P(Home)*P(O1.5), whereas true joint P(Home & O1.5)
    # excludes 1-0!
    fit = {"lh": 1.6, "la": 1.0}
    p_corr, how2 = acca.same_match_joint_prob([
        {"event_id": "m1", "match": "A v B", "label": "1X2: Home", "model_prob": 0.50},
        {"event_id": "m1", "match": "A v B", "label": "Total: Over 1.5", "model_prob": 0.72},
    ], fit=fit)
    assert how2 == "dc_matrix"
    assert 0.30 < p_corr < 0.50


def test_build_ev_acca_constraints_and_ev():
    cands = [
        {"event_id": "1", "league_code": "E0", "label": "1X2: Home", "odds": 1.90, "model_prob": 0.60},   # EV = +0.14
        {"event_id": "1", "league_code": "E0", "label": "Total: Over 2.5", "odds": 2.00, "model_prob": 0.58},  # same match
        {"event_id": "2", "league_code": "E0", "label": "1X2: Home", "odds": 1.80, "model_prob": 0.62},   # EV = +0.116
        {"event_id": "3", "league_code": "E0", "label": "1X2: Home", "odds": 1.75, "model_prob": 0.62},   # 3rd E0 match (capped)
        {"event_id": "4", "league_code": "D1", "label": "1X2: Home", "odds": 1.85, "model_prob": 0.60},   # EV = +0.11
        {"event_id": "5", "league_code": "I1", "label": "Total: Under 2.5", "odds": 1.80, "model_prob": 0.45},  # Negative EV
    ]
    res = acca.build_ev_acca(cands, max_legs=4, min_legs=2, min_ev=0.0, max_per_league=2)
    legs = res["legs"]
    assert len(legs) == 3  # 2 from E0 + 1 from D1; negative EV and 3rd E0 excluded
    assert len({l["event_id"] for l in legs}) == 3
    assert res["summary"]["ev"] > 0.0
    assert res["summary"]["kelly_frac"] > 0.0
    assert res["summary"]["assumes_cross_match_independence"] is True


def test_chronological_backtest(tmp_path):
    # Build 20 matches across 20 dates with odds and closing odds
    lines = ["Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,B365H,B365D,B365A,PSCH,PSCD,PSCA"]
    teams = [("StrongFC", "WeakFC", 3, 0, 1.40, 4.80, 8.00),
             ("WeakFC", "StrongFC", 0, 2, 7.50, 4.50, 1.45),
             ("MidFC", "WeakFC", 2, 1, 1.75, 3.60, 4.80),
             ("StrongFC", "MidFC", 2, 0, 1.65, 3.80, 5.20)]
    for idx in range(20):
        day = idx + 1
        h, a, hg, ag, oh, od, oa = teams[idx % 4]
        lines.append(f"E0,{day:02d}/09/2024,{h},{a},{hg},{ag},{oh},{od},{oa},{oh-0.02:.2f},{od},{oa}")
    csv_text = "\n".join(lines) + "\n"

    con = db.connect(str(tmp_path / "bt.db"))
    importer.import_csv_text(con, csv_text, "E0", "2425")

    report = backtest.run_backtest(con, "E0", warmup=10, min_ev=0.01)
    assert report["n_eval"] == 10
    assert 0.0 < report["model_brier"] < 1.0
    assert 0.0 < report["model_logloss"] < 2.0
    assert report["market_brier"] is not None
    assert len(report["calibration"]) >= 1
    assert report["max_drawdown_pct"] >= 0.0


def test_short_team_name_and_acca_odds_cap():
    # Regression: 1-letter team name "A" must not corrupt "Away" in markets._generic
    p_contra, how = acca.same_match_joint_prob([
        {"event_id": "m1", "match": "A v B", "market_id": "1", "pick": "Home", "label": "1X2: Home", "model_prob": 0.50},
        {"event_id": "m1", "match": "A v B", "market_id": "1", "pick": "Away", "label": "1X2: Away", "model_prob": 0.25},
    ])
    assert p_contra == 0.0 and how == "contradiction"

    # max_total_odds cap prevents oversized variance slips
    cands = [
        {"event_id": "1", "league_code": "E0", "label": "1X2: Home", "odds": 2.20, "model_prob": 0.50},
        {"event_id": "2", "league_code": "D1", "label": "1X2: Home", "odds": 2.20, "model_prob": 0.50},
        {"event_id": "3", "league_code": "I1", "label": "1X2: Home", "odds": 2.20, "model_prob": 0.50},
    ]
    res = acca.build_ev_acca(cands, max_legs=3, min_legs=2, max_total_odds=5.0)
    assert len(res["legs"]) == 2
    assert res["summary"]["total_odds"] <= 5.0
