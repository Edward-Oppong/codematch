"""Tests for Quantitative Pricing Upgrades (Sections 01-15):
- Proportional vs Power vs Shin de-vigging and favourite-longshot bias
- Push-aware fractional Kelly & per-event exposure caps
- Model estimation error gating & large-disagreement dampening
- Poisson anchor isolation (team totals don't overwrite match O/U 2.5)
- Pre-kickoff CLV, probability shift, sample-size n=(2.33*sigma/edge)^2 & holdout slice
"""
import datetime
import json
import time

import pytest

from app import store
from app.analysis import backtest, calibrate, devig, parlay_builder, poisson, reasoning, record, settle, target
from app.db import get_db
from conftest import future, make_league, upload


def test_devig_worked_example_and_lopsided_flb():
    # Paper Section 01/02 worked example: -125 (1.800) / +105 (2.050)
    assert devig.break_even(1.80) == pytest.approx(0.55556, abs=1e-4)
    assert devig.break_even(2.05) == pytest.approx(0.48780, abs=1e-4)
    assert devig.overround((1.80, 2.05)) == pytest.approx(0.04336, abs=1e-4)

    cmp_even = devig.compare_methods((1.80, 2.05))
    assert cmp_even["proportional"][0] == pytest.approx(0.5325, abs=1e-3)
    assert cmp_even["power"][0] == pytest.approx(0.5349, abs=1e-3)
    assert cmp_even["shin"][0] == pytest.approx(0.5339, abs=1e-3)
    assert sum(cmp_even["shin"]) == pytest.approx(1.0, abs=1e-8)
    assert sum(cmp_even["power"]) == pytest.approx(1.0, abs=1e-8)

    # Lopsided 3-way market: Shin and Power allocate more margin to the longshot than proportional
    cmp_lop = devig.compare_methods((1.15, 7.50, 18.00))
    assert cmp_lop["shin"][0] > cmp_lop["proportional"][0]
    assert cmp_lop["power"][0] > cmp_lop["proportional"][0]
    assert cmp_lop["shin"][2] < cmp_lop["proportional"][2]
    assert cmp_lop["max_spread"] > 0.01


def test_push_aware_kelly_and_sample_size_table():
    # Paper Section 10/11 worked example: 57.5% at -125 (1.800) -> 4.4% full, 1.1% quarter Kelly
    f_full = devig.kelly_fraction(0.575, 1.800, fraction=1.0, max_kelly=1.0)
    f_qtr = devig.kelly_fraction(0.575, 1.800, fraction=0.25, max_kelly=0.05)
    assert f_full == pytest.approx(0.04375, abs=1e-4)
    assert f_qtr == pytest.approx(0.01094, abs=1e-4)

    # Push-aware Kelly (e.g. DNB: 50% win, 25% push, 25% lose at odds 1.70)
    # EV = 0.50*1.70 + 0.25 - 1 = +0.10, f* = 0.10 / (0.70 * 0.75) = 0.19048
    f_push = devig.kelly_fraction(0.50, 1.70, push_prob=0.25, fraction=1.0, max_kelly=1.0)
    assert f_push == pytest.approx(0.10 / (0.70 * 0.75), abs=1e-4)

    # Negative EV -> 0.0
    assert devig.kelly_fraction(0.45, 1.80) == 0.0

    # Paper Section 09 sample-size table (sigma ~ 0.89 at -125)
    ss1 = devig.sample_size_check(edge=0.01, prob=0.575, odds=1.80)
    ss5 = devig.sample_size_check(edge=0.05, prob=0.575, odds=1.80)
    assert 41000 <= ss1["n_required"] <= 45000
    assert 1600 <= ss5["n_required"] <= 1850


def test_poisson_anchor_ignores_team_totals():
    # Home Total: Over 2.5 appearing after Total: Over 2.5 must NOT overwrite the match total anchor
    picks_list = [
        {"label": "1X2: Home", "odds": 1.80, "prob": 0.53},
        {"label": "1X2: Draw", "odds": 3.60, "prob": 0.26},
        {"label": "1X2: Away", "odds": 4.40, "prob": 0.21},
        {"label": "Total: Over 2.5", "odds": 1.90, "prob": 0.50},
        {"label": "Total: Under 2.5", "odds": 1.90, "prob": 0.50},
        {"label": "Home Total: Over 2.5", "odds": 3.80, "prob": 0.25},
        {"label": "Home Total: Under 2.5", "odds": 1.24, "prob": 0.75},
    ]
    anchors = poisson._extract_anchor_probs(picks_list)
    assert anchors is not None
    assert anchors[3] == pytest.approx(0.50, abs=1e-4)


def test_reasoning_error_gate_and_prices_only_kelly_zero():
    ctx_no_ev = {
        "sport_id": "sr:sport:1", "is_bb": False,
        "mkt_fit": {"lh": 1.5, "la": 1.2, "fit_err": 0.0005},
        "stat_fit": None, "reasoned_fit": {"lh": 1.5, "la": 1.2},
        "devig": {"1X2: Home": 0.54}, "evidence_depth": 0.0, "sr_ctx": {}, "inversions": [],
    }
    r0 = reasoning.reason_pick("1X2: Home", {"odds": 1.95, "prob": 0.52, "ret": 1.014, "cond": False}, ctx_no_ev)
    assert r0["basis"] == "prices only"
    assert r0["kelly_frac"] == 0.0
    assert r0["verdict"] != "STRONG"

    # With strong independent evidence AND edge clearing est_error -> positive Kelly & STRONG
    ctx_with_ev = {
        "sport_id": "sr:sport:1", "is_bb": False,
        "mkt_fit": {"lh": 1.6, "la": 1.0, "fit_err": 0.0002},
        "stat_fit": {"lh": 2.0, "la": 0.8}, "reasoned_fit": {"lh": 1.85, "la": 0.90},
        "devig": {"1X2: Home": 0.55}, "evidence_depth": 0.9, "sr_ctx": {}, "inversions": [],
    }
    r1 = reasoning.reason_pick("1X2: Home", {"odds": 1.95, "prob": 0.53, "ret": 1.0335, "cond": False}, ctx_with_ev)
    assert r1["clears_error"] is True
    assert r1["kelly_frac"] > 0.0
    assert r1["est_error"] < r1["prob_gap"]


def test_singles_does_not_recommend_1pct_on_pass_and_caps_event_exposure(app, client, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    client.post("/results/bankroll", data={"bankroll": "1000", "fraction": "0.5"})

    res = client.get("/quick?minp=1&lo=1.01&hi=50")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    # Without independent Sportradar stats, no stake is ever suggested
    assert "Judged on prices alone" in html and "% of bankroll" not in html and "Worth a stake (" not in html


def test_clv_ignores_post_kickoff_history_and_tracks_shown_picks(app):
    now_s = int(time.time())
    kickoff_ms = (now_s + 3600) * 1000
    with app.app_context():
        con = get_db()
        con.execute("INSERT INTO codes VALUES('B1', ?, 1, 'made', 0)", (now_s,))
        con.execute(
            "INSERT INTO selections VALUES('B1', 'sk1', 'ev_clv', 'A v B', 'PL', '1X2', 'Home', 2.20, ?, '1', '', '1', 0.45, 'home')",
            (kickoff_ms,),
        )
        # Pre-kickoff closing snapshot: 2.00; Post-kickoff live spike: 5.00 (must be ignored!)
        con.execute("INSERT INTO history VALUES('ev_clv', 'goals', '1X2: Home', 2.00, 0.49, ?)", (now_s + 3500,))
        con.execute("INSERT INTO history VALUES('ev_clv', 'goals', '1X2: Home', 5.00, 0.20, ?)", (now_s + 4500,))
        con.execute("INSERT INTO bets(code, stake, placed_at, payout) VALUES('B1', 100.0, ?, 220.0)", (now_s,))

        # Also test shown_picks CLV tracking
        record.remember(con, [{
            "event_id": "ev_clv", "label": "1X2: Home", "home": "A", "away": "B",
            "start_ms": kickoff_ms, "mid": "1", "spec": "", "odesc": "Home",
            "verdict": "GOOD", "odds": 2.20, "prob": 0.45, "adjusted": 0.48,
        }], "fb", now_s * 1000)

        bets_ = store.bets(con)
        legs_by_code = store.load_all_legs(con)
        clv = settle.clv_analysis(bets_, legs_by_code, con)
        assert clv["n"] == 1
        assert clv["n_tracked"] == 1
        assert clv["items"][0]["closing_odds"] == pytest.approx(2.00, abs=1e-4)
        assert clv["items"][0]["clv_pct"] == pytest.approx(10.0, abs=0.1)
        assert clv["avg_prob_shift"] > 4.0  # 1/2.00 - 1/2.20 = +4.55 pp

        s_clv = record.clv_summary(con)
        assert s_clv["n_shown"] == 1
        assert s_clv["n_tracked"] == 1
        assert s_clv["avg_clv_pct"] == pytest.approx(10.0, abs=0.1)


def test_backtest_holdout_and_sample_stats(app):
    with app.app_context():
        con = get_db()
        rows = []
        base = datetime.date(2024, 8, 1)
        for i in range(60):
            d = (base + datetime.timedelta(days=i * 2)).isoformat()
            rows.append((
                "football-data", "E1", "2425", d, f"Club{i % 6}", f"Club{(i + 1) % 6}",
                2, 0 if i % 2 == 0 else 1, 12, 8, 5, 3,
                2.05, 3.40, 3.60, 1.90, 1.90, 2.00, 3.40, 3.65,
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
        rep = backtest.run_backtest(con, "E1", warmup=15, min_ev=0.01)
        assert rep["n_eval"] == 45
        assert rep["holdout"] is not None
        assert rep["holdout"]["n_eval"] == 9


def test_round_robin_compounded_margin_and_scenarios():
    games = [
        [{"event_id": "1", "match": "A v B", "label": "1X2: Home", "odds": 1.80, "prob": 0.52, "ret": 0.936}],
        [{"event_id": "2", "match": "C v D", "label": "1X2: Home", "odds": 1.85, "prob": 0.50, "ret": 0.925}],
        [{"event_id": "3", "match": "E v F", "label": "1X2: Home", "odds": 1.90, "prob": 0.49, "ret": 0.931}],
        [{"event_id": "4", "match": "G v H", "label": "1X2: Home", "odds": 1.75, "prob": 0.54, "ret": 0.945}],
    ]
    rr = parlay_builder.build_round_robin(games, pool_size=4, fold_size=2, unit_stake=10.0, min_chance=0.45)
    assert rr["avg_margin_kept_pct"] > 10.0
    assert all("margin_kept_pct" in c and "exp_return" in c for c in rr["combinations"])
    assert all("min_return" in s and "max_return" in s for s in rr["scenarios"])


def test_restructured_quant_ui_surfaces(client, app, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps({"bizCode": 10000, "data": ev}))

    # 1. The picks page has its filters and each card its break-even (the internal workflow bar is no longer shown)
    s_html = client.get("/quick?minp=1&lo=1.01&hi=50").get_data(as_text=True)
    assert 'class="quant-pipeline"' not in s_html
    assert 'id="pick-filters"' in s_html and "More filters" in s_html
    assert "Break-even" in s_html

    # 2. Match lab shows Section 02 Shin vs Proportional vs Power normalization table
    g_html = client.get(f"/games/{ev['eventId']}").get_data(as_text=True)
    assert "Section 02" in g_html
    assert "Shin (Fair)" in g_html
    assert "Break-even (1/d)" in g_html

    # 3. Results & My Results show CLV proof sections outside collapsed details
    r_html = client.get("/results/").get_data(as_text=True)
    assert "Bankroll, CLV &amp; Statistical Proof" in r_html
    assert "Closing Line Value (CLV) Analysis" in r_html
    assert "Personal Calibration &amp; Empirical Edge" in r_html

