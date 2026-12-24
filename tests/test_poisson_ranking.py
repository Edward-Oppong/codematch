"""Tests for Dixon-Coles Poisson ranking, margin-stripping on Unders/Handicaps/Combos, and optimizer wiring."""
import pytest

from app.analysis import parlay_builder, picks, poisson, target


def _sample_priced():
    return {
        "1X2: Home": {"odds": 1.85, "prob": 0.52, "ret": 0.962, "family": "goals", "mid": "1", "spec": "", "oid": "1", "push": 0},
        "1X2: Draw": {"odds": 3.50, "prob": 0.27, "ret": 0.945, "family": "goals", "mid": "1", "spec": "", "oid": "2", "push": 0},
        "1X2: Away": {"odds": 4.40, "prob": 0.21, "ret": 0.924, "family": "goals", "mid": "1", "spec": "", "oid": "3", "push": 0},
        "Total: Over 2.5": {"odds": 1.85, "prob": 0.52, "ret": 0.962, "family": "goals", "mid": "18", "spec": "total=2.5", "oid": "12", "push": 0},
        # SportyBet-inflated Under probs
        "Total: Under 2.5": {"odds": 1.95, "prob": 0.56, "ret": 1.092, "family": "goals", "mid": "18", "spec": "total=2.5", "oid": "13", "push": 0},
        "Total: Under 3.5": {"odds": 1.32, "prob": 0.78, "ret": 1.030, "family": "goals", "mid": "18", "spec": "total=3.5", "oid": "13", "push": 0},
        "Total: Under 4.5": {"odds": 1.12, "prob": 0.92, "ret": 1.030, "family": "goals", "mid": "18", "spec": "total=4.5", "oid": "13", "push": 0},
        "Double Chance: Home/Draw": {"odds": 1.24, "prob": 0.77, "ret": 0.955, "family": "goals", "mid": "10", "spec": "", "oid": "9", "push": 0},
        "Home Total: Under 1.5": {"odds": 1.75, "prob": 0.58, "ret": 1.015, "family": "goals", "mid": "19", "spec": "total=1.5", "oid": "13", "push": 0},
        "Away Total: Over 0.5": {"odds": 1.55, "prob": 0.63, "ret": 0.976, "family": "goals", "mid": "20", "spec": "total=0.5", "oid": "12", "push": 0},
        "Asian Handicap: Home (-0.5)": {"odds": 1.85, "prob": 0.52, "ret": 0.962, "family": "goals", "mid": "16", "spec": "hcp=-0.5", "oid": "1", "push": 0},
        "Handicap: Home (0:1)": {"odds": 3.10, "prob": 0.30, "ret": 0.930, "family": "goals", "mid": "14", "spec": "hcp=0:1", "oid": "1", "push": 0},
        "1X2 & Total: Home & Under 3.5": {"odds": 2.40, "prob": 0.44, "ret": 1.056, "family": "goals", "mid": "37", "spec": "total=3.5", "oid": "1", "push": 0},
        "1H Total: Under 1.5": {"odds": 1.40, "prob": 0.75, "ret": 1.050, "family": "goals", "mid": "68", "spec": "total=1.5", "oid": "13", "push": 0},
        "Total Corners: Over 8.5": {"odds": 1.50, "prob": 0.65, "ret": 0.975, "family": "corners", "mid": "166", "spec": "total=8.5", "oid": "12", "push": 0},
    }


def test_score_matrix_normalized():
    mat = poisson._score_matrix(1.5, 1.1)
    total = sum(sum(row) for row in mat)
    assert total == pytest.approx(1.0, abs=1e-9)
    assert all(p >= 0.0 for row in mat for p in row)


def test_devig_anchors_prefer_odds_over_padded_prob():
    # Even if SportyBet sets Under 2.5 prob=0.70 (padded), odds 1.90 / 1.90 imply 0.50
    picks_list = [
        {"label": "1X2: Home", "odds": 2.50, "prob": 0.40},
        {"label": "1X2: Draw", "odds": 3.20, "prob": 0.31},
        {"label": "1X2: Away", "odds": 2.90, "prob": 0.34},
        {"label": "Total: Over 2.5", "odds": 1.90, "prob": 0.45},
        {"label": "Total: Under 2.5", "odds": 1.90, "prob": 0.70},
    ]
    anchors = poisson._extract_anchor_probs(picks_list)
    assert anchors is not None
    assert anchors[3] == pytest.approx(0.50, abs=1e-6)


def test_rank_prob_all_strips_under_inflation_and_covers_handicaps_combos_halves():
    priced = _sample_priced()
    rp = poisson.rank_prob_all(priced)

    # All Unders are deflated relative to SportyBet's padded prob
    assert rp["Total: Under 2.5"] < priced["Total: Under 2.5"]["prob"]
    assert rp["Total: Under 3.5"] < priced["Total: Under 3.5"]["prob"]
    assert rp["Total: Under 4.5"] < priced["Total: Under 4.5"]["prob"]
    assert rp["Home Total: Under 1.5"] < priced["Home Total: Under 1.5"]["prob"]
    assert rp["1H Total: Under 1.5"] < priced["1H Total: Under 1.5"]["prob"]

    # Handicaps and Combos are priced by the model
    assert 0.05 < rp["Asian Handicap: Home (-0.5)"] < 0.95
    assert 0.05 < rp["Handicap: Home (0:1)"] < 0.95
    assert 0.05 < rp["1X2 & Total: Home & Under 3.5"] < 0.60

    # Unmodelled markets (corners) fall back to raw prob unchanged
    assert rp["Total Corners: Over 8.5"] == pytest.approx(0.65)


def test_best_pick_and_from_priced_avoid_inflated_under():
    priced = _sample_priced()
    bp_raw = picks.best_pick(None, ["goals"], priced=priced, use_model=False)
    bp_model = picks.best_pick(None, ["goals"], priced=priced, use_model=True)
    assert bp_raw["pick"] == "Total: Under 4.5" or bp_raw["pick"] == "Total: Under 3.5"

    # Without Under 4.5, raw picks inflated Under 3.5 (0.78) over Double Chance (0.77),
    # whereas Poisson model picks Double Chance: Home/Draw
    priced_no_u45 = {k: v for k, v in priced.items() if k != "Total: Under 4.5"}
    assert picks.best_pick(None, ["goals"], priced=priced_no_u45, use_model=False)["pick"] == "Total: Under 3.5"
    assert picks.best_pick(None, ["goals"], priced=priced_no_u45, use_model=True)["pick"] == "Double Chance: Home/Draw"

    cands = target.from_priced("sr:match:1", "Team A v Team B", priced_no_u45)
    u35 = next(c for c in cands if c["label"] == "Total: Under 3.5")
    assert u35["prob"] == 0.78
    assert u35["rank_prob"] < 0.75


def test_parlay_builder_respects_rank_prob():
    games = [
        [
            {"event_id": "1", "match": "A v B", "label": "Total: Under 3.5", "odds": 1.32, "prob": 0.78, "rank_prob": 0.69, "ret": 1.03, "start_ms": 1000},
            {"event_id": "1", "match": "A v B", "label": "Double Chance: Home/Draw", "odds": 1.24, "prob": 0.77, "rank_prob": 0.77, "ret": 0.955, "start_ms": 1000},
        ],
        [
            {"event_id": "2", "match": "C v D", "label": "1X2: Home", "odds": 1.35, "prob": 0.72, "rank_prob": 0.72, "ret": 0.972, "start_ms": 9000000},
        ],
    ]
    staggered = parlay_builder.build_time_staggered(games, n_legs=2)
    assert staggered["legs"][0]["label"] == "Double Chance: Home/Draw"


def test_devig_non_goal_markets_in_rank_prob_all():
    # Complete 2-way Corners market with padded prob (0.58 + 0.50 = 1.08)
    # Odds 1.80 / 2.00 -> fair probs: (1/1.80)/(1/1.80 + 1/2.00) = 0.52632 / 0.47368
    priced = {
        "Total Corners: Over 8.5": {"odds": 1.80, "prob": 0.58, "ret": 1.044, "family": "corners", "mid": "166", "spec": "total=8.5", "oid": "12", "push": 0},
        "Total Corners: Under 8.5": {"odds": 2.00, "prob": 0.50, "ret": 1.000, "family": "corners", "mid": "166", "spec": "total=8.5", "oid": "13", "push": 0},
        # Single-sided unmodelled prop (no pair) falls back to raw prob
        "Single Prop: Yes": {"odds": 2.50, "prob": 0.38, "ret": 0.950, "family": "other", "mid": "999", "spec": "", "oid": "1", "push": 0},
    }
    rp = poisson.rank_prob_all(priced)
    assert rp["Total Corners: Over 8.5"] == pytest.approx(0.52632, abs=1e-4)
    assert rp["Total Corners: Under 8.5"] == pytest.approx(0.47368, abs=1e-4)
    assert rp["Single Prop: Yes"] == pytest.approx(0.38)


def test_direct_1h_anchor_fitting():
    priced = _sample_priced()
    priced.update({
        "1H 1X2: Home": {"odds": 2.40, "prob": 0.40, "ret": 0.96, "family": "goals", "mid": "60", "spec": "", "oid": "1", "push": 0},
        "1H 1X2: Draw": {"odds": 2.20, "prob": 0.43, "ret": 0.946, "family": "goals", "mid": "60", "spec": "", "oid": "2", "push": 0},
        "1H 1X2: Away": {"odds": 4.80, "prob": 0.19, "ret": 0.912, "family": "goals", "mid": "60", "spec": "", "oid": "3", "push": 0},
        "1H Total: Over 1.5": {"odds": 2.60, "prob": 0.37, "ret": 0.962, "family": "goals", "mid": "68", "spec": "total=1.5", "oid": "12", "push": 0},
        "1H Total: Under 1.5": {"odds": 1.48, "prob": 0.72, "ret": 1.066, "family": "goals", "mid": "68", "spec": "total=1.5", "oid": "13", "push": 0},
    })
    rp = poisson.rank_prob_all(priced)
    # 1H Under 1.5 should be deflated from SportyBet's 0.72 toward the ~0.637 fair 1H odds share
    assert rp["1H Total: Under 1.5"] < 0.68


def test_usable_handles_none_rank_prob():
    assert target.usable({"prob": 0.70, "rank_prob": None, "odds": 1.40}) is True
    assert target.usable({"prob": 0.0, "rank_prob": None, "odds": 1.40}) is False
