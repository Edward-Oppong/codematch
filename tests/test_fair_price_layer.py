"""Layer 4 (fair price): margin removal, the goal model's anchors and Kelly staking, each checked against an
independent calculation."""
import math
import random

from app.analysis import devig, markets, poisson


def _picks(arsenal, family="goals"):
    return [{"label": k, "odds": v["odds"], "prob": v["prob"]} for k, v in markets.build_priced(arsenal, family).items()]


def test_extra_totals_come_only_from_the_full_game_total(arsenal):
    got = poisson._extract_extra_total_anchors(_picks(arsenal))
    want35 = devig.normalize((3.00, 1.41), method="smart")[0]          # market 18, total=3.5
    assert abs(got[3.5] - want35) < 1e-9
    assert 0.25 < got[3.5] < 0.40 and 0.10 < got[4.5] < 0.25            # not a combo's or a time window's price


def test_a_combo_price_never_becomes_an_anchor():
    picks = [{"label": "Total: Over 3.5", "odds": 3.0, "prob": 0.30}, {"label": "Total: Under 3.5", "odds": 1.41, "prob": 0.70},
             {"label": "Combo: Home/Away & Over 3.5", "odds": 3.25, "prob": 0.30},
             {"label": "Combo: Home/Away & Under 3.5", "odds": 9.0, "prob": 0.10}]
    assert abs(poisson._extract_extra_total_anchors(picks)[3.5] - devig.normalize((3.0, 1.41), "smart")[0]) < 1e-9


def test_goal_model_reproduces_the_market_it_is_fitted_to(arsenal):
    picks = _picks(arsenal)
    fit = poisson.fit_event(picks)
    th, td, ta, to25 = poisson._extract_anchor_probs(picks)
    ph, pd, pa, po = poisson._match_probs(fit["lh"], fit["la"])
    assert fit["fit_err"] < 0.002
    assert max(abs(ph - th), abs(pd - td), abs(pa - ta), abs(po - to25)) < 0.025


def test_score_matrix_is_a_distribution_and_dixon_coles_lifts_the_low_draws():
    mat = poisson._score_matrix(1.4, 1.1)
    assert abs(sum(sum(r) for r in mat) - 1.0) < 1e-9 and all(x >= 0 for r in mat for x in r)
    plain = poisson._score_matrix(1.4, 1.1, 0.0)
    assert mat[0][0] > plain[0][0] and mat[1][1] > plain[1][1] and mat[1][0] < plain[1][0]


def test_margin_removal_properties():
    random.seed(7)
    for _ in range(500):
        n = random.choice([2, 3, 4])
        q = [random.random() + 0.05 for _ in range(n)]
        s0, marg = sum(q), 1 + random.uniform(0.01, 0.15)
        odds = [1 / (x / s0 * marg) for x in q]
        if min(odds) <= 1.0:
            continue
        for method in ("proportional", "power", "shin"):
            p = devig.normalize(odds, method)
            assert abs(sum(p) - 1) < 1e-6 and all(0 < x < 1 for x in p)
            assert sorted(range(n), key=lambda i: odds[i]) == sorted(range(n), key=lambda i: -p[i])
        # the margin is taken out of longshots at least as hard as favourites by Shin and Power
        prop, shin = devig.proportional(odds), devig.shin(odds)
        longshot = max(range(n), key=lambda i: odds[i])
        assert shin[longshot] <= prop[longshot] + 1e-9


def test_kelly_with_a_refund_matches_a_numerical_maximum():
    p, push, odds = 0.45, 0.10, 2.4
    loss = 1 - p - push
    b = odds - 1
    best = max((i / 10000 for i in range(0, 9990)),
               key=lambda f: p * math.log(1 + f * b) + loss * math.log(1 - f))
    assert abs(devig.kelly_fraction(p, odds, push, fraction=1.0, max_kelly=1.0) - best) < 2e-3


def test_kelly_is_zero_without_an_edge_and_capped_with_one():
    assert devig.kelly_fraction(0.40, 2.0) == 0.0                                   # fair price or worse
    assert devig.kelly_fraction(0.90, 3.0, fraction=1.0, max_kelly=0.05) == 0.05    # the cap holds


def test_a_full_time_and_half_combo_is_not_priced_on_the_full_time_grid(arsenal):
    fit = poisson.fit_event(_picks(arsenal))
    for lbl in ("Double Chance & 1H BTTS: Home/Draw & Yes", "Double Chance & 2H BTTS: Draw/Away & No"):
        assert poisson.model_prob(fit, lbl) is None
    assert poisson.model_prob(fit, "2H Double Chance & Total: Home/Draw & Over 1.5") is not None


def test_model_chances_stay_close_to_the_bookmakers_on_every_goal_pick(arsenal):
    priced = markets.build_priced(arsenal, "goals")
    model = poisson.rank_prob_all(priced)
    worst = max(abs(model[k] - v["prob"]) for k, v in priced.items() if v.get("prob") is not None and not v.get("push") and not v.get("cond"))
    assert worst < 0.06          # a pick the model prices 20 points away from the market is a parsing bug, not an edge
