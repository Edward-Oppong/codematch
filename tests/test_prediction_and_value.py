"""Tests for CodeMatch 3.0 Phase 2 & 3 — Independent Elo, Dixon-Coles, Ensemble & Value Detection."""
import pytest

from app import db
from app.analysis import dc_model, elo, value
from app.sources.football_data import importer


LEAGUE_CSV = """Div,Date,HomeTeam,AwayTeam,FTHG,FTAG
E0,01/08/2024,StrongFC,WeakFC,3,0
E0,08/08/2024,WeakFC,StrongFC,0,3
E0,15/08/2024,StrongFC,MidFC,2,0
E0,22/08/2024,MidFC,WeakFC,2,1
E0,29/08/2024,StrongFC,WeakFC,4,0
E0,05/09/2024,MidFC,StrongFC,0,2
E0,12/09/2024,WeakFC,MidFC,1,2
E0,19/09/2024,StrongFC,MidFC,3,1
E0,26/09/2024,WeakFC,StrongFC,0,2
E0,03/10/2024,MidFC,WeakFC,1,0
"""


def test_elo_ratings_and_1x2(tmp_path):
    con = db.connect(str(tmp_path / "elo.db"))
    importer.import_csv_text(con, LEAGUE_CSV, "E0", "2425")

    ratings = elo.compute_ratings(con, "E0", before_date="2024-10-10")
    assert ratings["StrongFC"] > ratings["MidFC"] > ratings["WeakFC"]

    ph, pd, pa = elo.predict_1x2(ratings, "StrongFC", "WeakFC")
    assert ph + pd + pa == pytest.approx(1.0, abs=1e-4)
    assert ph > pa and ph > pd


def test_independent_dc_model_and_leak_free(tmp_path):
    con = db.connect(str(tmp_path / "dc.db"))
    importer.import_csv_text(con, LEAGUE_CSV, "E0", "2425")

    m = dc_model.fit_league_model(con, "E0", before_date="2024-10-10")
    assert m is not None
    assert m["n_matches"] == 10
    assert m["att"]["StrongFC"] > m["att"]["WeakFC"]
    assert m["def"]["StrongFC"] < m["def"]["WeakFC"]

    lh, la = dc_model.predict_lambdas(m, "StrongFC", "WeakFC")
    assert lh > la

    p_o25 = dc_model.predict_label(m, "StrongFC", "WeakFC", "Total: Over 2.5")
    p_u25 = dc_model.predict_label(m, "StrongFC", "WeakFC", "Total: Under 2.5")
    assert p_o25 is not None and p_u25 is not None
    assert p_o25 + p_u25 == pytest.approx(1.0, abs=1e-4)

    # Strictly before any match: returns None
    assert dc_model.fit_league_model(con, "E0", before_date="2024-08-01") is None


def test_value_detection_and_kelly():
    # Exact formula with market_prior=0: p = 0.60, odds = 1.90 -> EV = 0.14
    v = value.evaluate_selection(0.60, 1.90, market_prob=0.50, sample_n=12, market_prior=0.0)
    assert v["ev"] == pytest.approx(0.14, abs=1e-5)
    assert v["edge"] == pytest.approx(0.10, abs=1e-5)
    assert v["kelly_frac"] > 0.0
    assert v["confidence"] == "high"
    assert v["is_value"] is True

    # Default market_prior=0.10 shrinks eff_prob toward market_prob (0.59 -> EV = 0.121)
    v_shrunk = value.evaluate_selection(0.60, 1.90, market_prob=0.50, sample_n=12)
    assert v_shrunk["eff_prob"] == pytest.approx(0.59, abs=1e-5)
    assert v_shrunk["ev"] == pytest.approx(0.121, abs=1e-5)

    # Negative EV -> Kelly = 0.0, not value
    v_bad = value.evaluate_selection(0.40, 1.90, market_prob=0.50, sample_n=12)
    assert v_bad["ev"] < 0
    assert v_bad["kelly_frac"] == 0.0
    assert v_bad["is_value"] is False

    # Low sample size -> low confidence, is_value is False even if EV > 0
    v_low = value.evaluate_selection(0.60, 1.90, market_prob=0.50, sample_n=2)
    assert v_low["confidence"] == "low"
    assert v_low["is_value"] is False


def test_evaluate_match_1x2_end_to_end(tmp_path):
    con = db.connect(str(tmp_path / "val.db"))
    importer.import_csv_text(con, LEAGUE_CSV, "E0", "2425")

    res = value.evaluate_match_1x2(
        con, "E0", "StrongFC", "WeakFC", "2024-10-10",
        odds_h=1.40, odds_d=5.00, odds_a=8.50,
    )
    assert res is not None
    assert res["sample_n"] >= 5
    assert sum(res["ensemble_probs"]) == pytest.approx(1.0, abs=1e-4)
    assert res["Home"]["model_prob"] > res["Away"]["model_prob"]


def test_common_aliases_and_extreme_edge_guard():
    from app.analysis import features
    assert features.normalize_team("Manchester United") == "Man United"
    assert features.normalize_team("Paris Saint-Germain") == "Paris SG"

    # Extreme disagreement (> 18pp edge vs market) is flagged & blocked from value/Kelly
    v_ext = value.evaluate_selection(0.75, 2.50, market_prob=0.40, sample_n=12)
    assert v_ext["extreme_disagreement"] is True
    assert v_ext["is_value"] is False
    assert v_ext["kelly_frac"] == 0.0


def test_rest_adjusted_lambdas():
    lh, la = dc_model.rest_adjusted_lambdas(1.60, 1.20, home_rest=2, away_rest=7)
    assert lh < 1.60 and la == 1.20
    lh2, la2 = dc_model.rest_adjusted_lambdas(1.60, 1.20, home_rest=7, away_rest=2)
    assert lh2 == 1.60 and la2 < 1.20
