"""Layer 5 (reasoning): with no independent evidence the reasoned chance is the de-vigged price, and stats move it
only by what they change in the model."""
from app.analysis import markets, reasoning


def _match(arsenal, sr_ctx=None):
    return reasoning.reason_match(markets.build_priced(arsenal, "goals"), sr_ctx=sr_ctx, event_id="e")


def _side(gf, ga):
    return {"found": True, "n_recent": 8, "avg_gf": gf, "avg_ga": ga, "form_5": 1.0,
            "standing": {"played_home": 9, "played_away": 9, "gf_home": gf * 9, "ga_home": ga * 9,
                         "gf_away": gf * 9, "ga_away": ga * 9},
            "home_n": 6, "away_n": 6, "home_avg_gf": gf, "home_avg_ga": ga, "away_avg_gf": gf, "away_avg_ga": ga}


def test_without_stats_the_reasoned_chance_is_the_devigged_price(arsenal):
    R = _match(arsenal)["by_label"]
    off = [k for k, r in R.items() if r["trace"]["model"] is not None and "Handicap" not in k and abs(r["reasoned_prob"] - r["mkt_prob"]) > 1e-4]
    assert off == []                      # the model's misfit against the price was leaking in as a fake edge
    assert all(r["basis"] == "prices only" and r["kelly_frac"] == 0 and r["verdict"] != "STRONG" for r in R.values())


def test_stats_move_the_chance_in_their_direction_and_stay_bounded(arsenal):
    base = _match(arsenal)["by_label"]
    ctx = {"home": _side(0.8, 2.0), "away": _side(2.4, 0.7), "h2h_summary": {}, "h2h_rates": {}}
    got = _match(arsenal, ctx)["by_label"]
    assert got["1X2: Away"]["reasoned_prob"] > base["1X2: Away"]["reasoned_prob"]
    assert got["1X2: Home"]["reasoned_prob"] < base["1X2: Home"]["reasoned_prob"]
    for k, r in got.items():
        assert 0 < r["reasoned_prob"] < 1
        assert abs(r["reasoned_prob"] - r["mkt_prob"]) <= 0.25, k       # evidence cannot overturn the market
        assert r["kelly_frac"] <= 0.05


def test_no_pick_gets_a_stake_without_clearing_its_error_band(arsenal):
    ctx = {"home": _side(0.8, 2.0), "away": _side(2.4, 0.7), "h2h_summary": {}, "h2h_rates": {}}
    for r in _match(arsenal, ctx)["by_label"].values():
        if r["kelly_frac"] > 0:
            assert r["clears_error"] and r["reasoned_ev"] > 0 and r["basis"] == "prices and stats"


def test_a_long_shot_is_never_lifted_above_its_own_devigged_price(arsenal):
    r = _match(arsenal)["by_label"]["Combo: Draw & Over 4.5"]       # odds 135, de-vigged chance 0.13%
    assert r["reasoned_prob"] <= r["mkt_prob"] + 1e-9 and r["ev_pct"] < 0


def test_stats_cannot_pull_a_chance_far_from_the_market_in_either_direction(arsenal):
    ctx = {"home": _side(0.8, 2.0), "away": _side(2.4, 0.7), "h2h_summary": {}, "h2h_rates": {}}
    got = _match(arsenal, ctx)["by_label"]["1X2: Home"]
    assert got["mkt_prob"] - got["reasoned_prob"] <= 0.20
