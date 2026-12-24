"""Tests for Basketball Independent Models (ORtg/DRtg + MOV Elo + B2B Fatigue + Walk-Forward Backtest)."""
import datetime
import json
import time

from conftest import upload
from test_basketball import _make_bb_event

from app.analysis import bb_backtest, bb_elo, bb_features, bb_rating
from app.db import connect
from app.sources.basketball_data import importer as bb_importer


def _seed_bb_season(con, league_code="NBA", n_games=48):
    """Seed a deterministic synthetic NBA-like schedule with boxscore stats and odds."""
    teams = ["Boston Celtics", "Denver Nuggets", "Milwaukee Bucks", "Phoenix Suns", "Miami Heat", "Los Angeles Lakers"]
    strength = {
        "Boston Celtics": 10.0,
        "Denver Nuggets": 6.0,
        "Milwaukee Bucks": 3.0,
        "Phoenix Suns": 0.0,
        "Miami Heat": -4.0,
        "Los Angeles Lakers": -7.0,
    }
    pairs = [(h, a) for i, h in enumerate(teams) for j, a in enumerate(teams) if i != j]
    start = datetime.date(2025, 11, 1)
    rows = []
    for idx in range(n_games):
        d_str = (start + datetime.timedelta(days=(idx // 2) * 2)).isoformat()
        h, a = pairs[idx % len(pairs)]
        diff = strength[h] - strength[a] + 3.0  # +3 home court
        hp = int(round(112 + 0.5 * diff + ((idx % 5) - 2)))
        ap = int(round(112 - 0.5 * diff - ((idx % 4) - 1)))
        if hp == ap:
            hp += 2
        rows.append({
            "source": "csv",
            "league_code": league_code,
            "season": "2526",
            "match_date": d_str,
            "home_team": h,
            "away_team": a,
            "home_pts": hp,
            "away_pts": ap,
            "home_q1": hp // 4, "away_q1": ap // 4,
            "home_q2": hp // 4, "away_q2": ap // 4,
            "home_q3": hp // 4, "away_q3": ap // 4,
            "home_q4": hp - 3 * (hp // 4), "away_q4": ap - 3 * (ap // 4),
            "went_ot": 0,
            "home_fga": 86, "home_fta": 22, "home_orb": 10, "home_tov": 12,
            "away_fga": 85, "away_fta": 20, "away_orb": 9, "away_tov": 14,
            "odds_h": 1.75 if diff > 0 else 2.25,
            "odds_a": 2.15 if diff > 0 else 1.70,
            "spread_line": -round(diff * 0.8 + 0.5, 1),
            "odds_spread_h": 1.91,
            "odds_spread_a": 1.91,
            "total_line": 222.5,
            "odds_over": 1.91,
            "odds_under": 1.91,
            "close_h": 1.72 if diff > 0 else 2.20,
            "close_a": 2.18 if diff > 0 else 1.72,
        })
    bb_importer.upsert_rows(con, rows)


def test_espn_basketball_parser_and_csv_import(tmp_path):
    con = connect(str(tmp_path / "bb_imp.db"))
    espn_json = {
        "events": [{
            "date": "2026-01-15T00:00Z",
            "competitions": [{
                "status": {"type": {"completed": True}},
                "competitors": [
                    {
                        "homeAway": "home", "score": "118",
                        "team": {"displayName": "Boston Celtics"},
                        "linescores": [{"value": 30}, {"value": 28}, {"value": 31}, {"value": 29}],
                        "statistics": [
                            {"name": "fieldGoalsAttempted", "displayValue": "88"},
                            {"name": "freeThrowsAttempted", "displayValue": "24"},
                            {"name": "offensiveRebounds", "displayValue": "11"},
                            {"name": "turnovers", "displayValue": "10"},
                        ],
                    },
                    {
                        "homeAway": "away", "score": "110",
                        "team": {"displayName": "Miami Heat"},
                        "linescores": [{"value": 25}, {"value": 29}, {"value": 27}, {"value": 29}],
                        "statistics": [
                            {"name": "fieldGoalsAttempted", "displayValue": "84"},
                            {"name": "freeThrowsAttempted", "displayValue": "18"},
                            {"name": "offensiveRebounds", "displayValue": "8"},
                            {"name": "turnovers", "displayValue": "15"},
                        ],
                    },
                ],
                "odds": [{"overUnder": 223.5, "spread": -6.5, "homeTeamOdds": {"moneyLine": -240}, "awayTeamOdds": {"moneyLine": 200}}],
            }],
        }],
    }
    parsed = bb_importer.parse_espn_scoreboard(espn_json, "NBA", "2526")
    assert len(parsed) == 1
    r = parsed[0]
    assert r["home_pts"] == 118 and r["away_pts"] == 110
    assert r["spread_line"] == -6.5 and r["total_line"] == 223.5
    assert r["odds_h"] == 1.417 and r["odds_a"] == 3.0
    assert bb_importer.upsert_rows(con, parsed) == 1

    csv_text = "date,home_team,away_team,home_pts,away_pts,odds_h,odds_a,spread_line,total_line\n2026-01-16,Denver Nuggets,Phoenix Suns,121,115,1.65,2.30,-4.5,229.5\n"
    assert bb_importer.import_csv_text(con, csv_text, "NBA", "2526") == 1
    assert con.execute("SELECT COUNT(*) FROM historical_bb_matches").fetchone()[0] == 2
    con.close()


def test_basketball_b2b_and_3in4_fatigue_loop(tmp_path):
    con = connect(str(tmp_path / "bb_fat.db"))
    csv_text = "\n".join([
        "date,home_team,away_team,home_pts,away_pts,home_fga,home_fta,home_orb,home_tov,away_fga,away_fta,away_orb,away_tov",
        "2026-01-10,Boston Celtics,Miami Heat,115,102,86,22,10,11,84,18,8,14",
        "2026-01-12,Miami Heat,Boston Celtics,105,112,85,20,9,13,88,24,11,10",
        "2026-01-13,Los Angeles Lakers,Boston Celtics,108,110,87,21,9,12,85,19,10,12",
    ])
    bb_importer.import_csv_text(con, csv_text, "NBA", "2526")

    # On 2026-01-14, Boston played on Jan 10, Jan 12, and Jan 13 -> B2B (rest=1), 3-in-4 (played Jan 12 & 13), road streak 2
    ctx = bb_features.team_schedule_context(con, "Boston Celtics", "2026-01-14", is_away=True, league_code="NBA")
    assert ctx["played"] == 3
    assert ctx["rest_days"] == 1
    assert ctx["is_b2b"] is True
    assert ctx["is_3in4"] is True
    assert ctx["road_streak"] == 2
    assert ctx["fatigue_pts"] < -2.5
    assert ctx["avg_pace"] is not None and ctx["avg_ortg"] is not None
    con.close()


def test_basketball_mov_elo_efficiency_and_backtest(tmp_path):
    con = connect(str(tmp_path / "bb_bt.db"))
    _seed_bb_season(con, "NBA", n_games=48)

    rm = bb_rating.fit_league_model(con, "NBA", "2026-02-01")
    assert rm is not None and rm["use_poss"] is True
    er = bb_elo.compute_ratings(con, "NBA", "2026-02-01")
    assert er["Boston Celtics"] > er["Los Angeles Lakers"]

    pred_strong = bb_rating.predict_match(rm, "Boston Celtics", "Los Angeles Lakers", con=con)
    assert pred_strong["exp_diff"] > 5.0 and pred_strong["p_home"] > 0.65

    # Backtest runs chronologically with ATS, Totals, and Moneyline metrics
    bt = bb_backtest.run_backtest(con, "NBA", warmup=18, min_ev=0.02)
    assert bt["n_eval"] == 30
    assert 0.0 < bt["model_brier"] < 0.35
    assert bt["ats_n_eval"] > 0 and bt["ats_accuracy_pct"] is not None
    assert bt["ou_n_eval"] > 0 and bt["ou_accuracy_pct"] is not None
    con.close()


def test_basketball_models_route_and_ev_scanner(app, client):
    with app.app_context():
        from app.db import get_db
        _seed_bb_season(get_db(), "NBA", n_games=42)

    bb_ev = _make_bb_event("sr:match:77001", "Boston Celtics", "Los Angeles Lakers", hours=18)
    # Give Lakers generous mispriced odds or Celtics generous odds so EV > 0 triggers in scanner
    bb_ev["markets"][0]["outcomes"] = [
        {"id": "4", "desc": "Home", "odds": "1.65", "probability": "0.58", "isActive": 1},
        {"id": "5", "desc": "Away", "odds": "2.40", "probability": "0.42", "isActive": 1},
    ]
    bb_league = {
        "bizCode": 10000,
        "data": [{
            "id": "sr:tournament:132", "name": "NBA 26/27", "categoryName": "USA",
            "sportId": "sr:sport:2", "events": [bb_ev],
        }],
    }
    upload(client, json.dumps(bb_league))

    r = client.get("/basketball/models?league=NBA&warmup=15")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Independent Basketball Models" in html
    assert "ATS Spread Acc." in html
    assert "Totals O/U Acc." in html
    assert "Boston Celtics v Los Angeles Lakers" in html

    # CSV upload endpoint works too
    csv_data = "date,home_team,away_team,home_pts,away_pts\n2026-01-20,Miami Heat,Phoenix Suns,108,104\n"
    resp = client.post("/basketball/models/upload", data={"league_code": "NBA", "season": "2526", "csv_text": csv_data})
    assert resp.status_code == 200 and "Imported 1 historical basketball matches" in resp.get_data(as_text=True)


def test_audit_fixes_cross_sport_ot_season_and_settlement(tmp_path):
    from app import store
    from app.analysis import basketball, features, settle
    from app.sources.sportybet import importer as sb_imp, parse

    con = connect(str(tmp_path / "audit.db"))

    # 1. Cross-sport Sportradar form isolation (Barcelona football vs Barcelona basketball)
    con.execute(
        "INSERT INTO team_form_cache (team_id, team_name, fetched_at, form_5, recent_json, sport_id) VALUES (?,?,?,?,?,?)",
        (1001, "Barcelona", int(time.time()), 0.85, json.dumps([{"result": "L"}]), "sr:sport:1"),
    )
    con.execute(
        "INSERT INTO team_form_cache (team_id, team_name, fetched_at, form_5, recent_json, sport_id) VALUES (?,?,?,?,?,?)",
        (2002, "Barcelona", int(time.time()), 1.25, json.dumps([{"result": "W"}]), "sr:sport:2"),
    )
    con.commit()
    assert features.sportradar_form(con, "Barcelona", sport_id="sr:sport:1")["form_5"] == 0.85
    assert features.sportradar_form(con, "Barcelona", sport_id="sr:sport:2")["form_5"] == 1.25

    # 2. Cross-competition fatigue (Euroleague game sees prior Liga ACB weekend game)
    bb_importer.import_csv_text(
        con, "date,home_team,away_team,home_pts,away_pts\n2026-02-01,Barcelona,Baskonia,88,80\n",
        league_code="ACB", season="2526",
    )
    ctx_cross = bb_features.team_schedule_context(con, "Barcelona", "2026-02-02", is_away=True, league_code="EURO")
    assert ctx_cross["is_b2b"] is True and ctx_cross["played"] == 1

    # 3. OT normalization in bb_rating + season regression in bb_elo + cache invalidation
    _seed_bb_season(con, "NBA", n_games=24)
    # Add an extreme 2OT game without breaking regulation pace/total projection
    bb_importer.upsert_rows(con, [{
        "source": "csv", "league_code": "NBA", "season": "2526", "match_date": "2025-12-10",
        "home_team": "Boston Celtics", "away_team": "Miami Heat",
        "home_pts": 148, "away_pts": 144,
        "home_q1": 28, "away_q1": 26, "home_q2": 27, "away_q2": 29,
        "home_q3": 26, "away_q3": 25, "home_q4": 25, "away_q4": 26,
        "went_ot": 1,
        "home_fga": 105, "home_fta": 30, "home_orb": 12, "home_tov": 15,
        "away_fga": 104, "away_fta": 28, "away_orb": 11, "away_tov": 16,
        "odds_h": 1.60, "odds_a": 2.45,
        "spread_line": -4.5, "odds_spread_h": 1.91, "odds_spread_a": 1.91,
        "total_line": 220.5, "odds_over": 1.91, "odds_under": 1.91,
        "close_h": 1.58, "close_a": 2.48,
    }])
    rm_ot = bb_rating.fit_league_model(con, "NBA", "2025-12-15")
    assert rm_ot is not None and rm_ot["base_rtg"] < 120.0

    bt1 = bb_backtest.run_backtest(con, "NBA", warmup=10, min_ev=0.02)
    # Update odds in place via ON CONFLICT UPDATE -> cache must recompute instead of serving stale report
    bb_importer.upsert_rows(con, [{
        "source": "csv", "league_code": "NBA", "season": "2526", "match_date": "2025-12-10",
        "home_team": "Boston Celtics", "away_team": "Miami Heat",
        "home_pts": 148, "away_pts": 144,
        "home_q1": 28, "away_q1": 26, "home_q2": 27, "away_q2": 29,
        "home_q3": 26, "away_q3": 25, "home_q4": 25, "away_q4": 26,
        "went_ot": 1,
        "home_fga": 105, "home_fta": 30, "home_orb": 12, "home_tov": 15,
        "away_fga": 104, "away_fta": 28, "away_orb": 11, "away_tov": 16,
        "odds_h": 3.50, "odds_a": 1.30,
        "spread_line": -4.5, "odds_spread_h": 1.91, "odds_spread_a": 1.91,
        "total_line": 220.5, "odds_over": 1.91, "odds_under": 1.91,
        "close_h": 3.40, "close_a": 1.32,
    }])
    bt2 = bb_backtest.run_backtest(con, "NBA", warmup=10, min_ev=0.02)
    assert bt1["n_eval"] == bt2["n_eval"]
    assert bt1["market_brier"] != bt2["market_brier"]

    # Season boundary mean reversion
    er_before = bb_elo.compute_ratings(con, "NBA", "2026-01-01")
    bb_importer.import_csv_text(
        con, "date,home_team,away_team,home_pts,away_pts\n2026-10-22,Miami Heat,Boston Celtics,100,99\n",
        league_code="NBA", season="2627",
    )
    er_after = bb_elo.compute_ratings(con, "NBA", "2026-10-25")
    assert abs(er_after["Boston Celtics"] - bb_elo.BASE_ELO) < abs(er_before["Boston Celtics"] - bb_elo.BASE_ELO)

    # 4. Quarter & Regular-Time vs OT settlement via result_periods + sync_settled_events spreads/totals
    ev = _make_bb_event("sr:match:88001", "Boston Celtics", "Miami Heat", hours=-5)
    ev["matchStatus"] = "Ended"
    ev["gameScore"] = ["28:24", "27:26", "25:25", "24:29", "12:6"]  # tied 104-104 after reg; 116-110 after OT
    ev["setScore"] = "116:110"
    sb_imp.import_text(con, json.dumps({"bizCode": 10000, "data": ev}))

    res = store.results(con).get("sr:match:88001")
    per = store.result_periods(con).get("sr:match:88001")
    assert res == (55, 50, 61, 60) and per["reg"] == (104, 104) and per["went_ot"] is True
    # Regular-time 1X2 settled as Draw (void/lost for Home), Overtime=Yes wins, Q1 Home Total Over 27.5 wins!
    assert settle.leg_status({"event_id": "sr:match:88001", "sport_id": "sr:sport:2", "market_id": "1", "specifier": "", "pick": "Home", "match": "Boston Celtics v Miami Heat"}, res, periods=per) == "lost"
    assert settle.leg_status({"event_id": "sr:match:88001", "sport_id": "sr:sport:2", "market_id": "1", "specifier": "", "pick": "Draw", "match": "Boston Celtics v Miami Heat"}, res, periods=per) == "won"
    assert settle.leg_status({"event_id": "sr:match:88001", "sport_id": "sr:sport:2", "market_id": "220", "specifier": "", "pick": "Yes", "match": "Boston Celtics v Miami Heat"}, res, periods=per) == "won"
    assert basketball.settle_from_score("236", "quarternr=1", "Over 50.5", ("Boston Celtics", "Miami Heat"), res, "1st Quarter Total", periods=per) == "won"
    assert basketball.settle_from_score("236", "quarternr=4", "Over 50.5", ("Boston Celtics", "Miami Heat"), res, "4th Quarter Total", periods=per) == "won"
    assert basketball.settle_from_score("302", "quarternr=1", "Home", ("Boston Celtics", "Miami Heat"), res, "1st Quarter DNB", periods=per) == "won"

    # Settled event sync also captures spread_line, total_line, and quarter scores!
    synced_n = bb_importer.sync_settled_events(con)
    assert synced_n >= 1
    row_synced = con.execute(
        "SELECT spread_line, total_line, home_q1, went_ot FROM historical_bb_matches WHERE match_date=? AND home_team='Boston Celtics'",
        (datetime.datetime.fromtimestamp(ev["estimateStartTime"] / 1000, datetime.timezone.utc).date().isoformat(),),
    ).fetchone()
    assert row_synced is not None and row_synced["spread_line"] is not None and row_synced["total_line"] is not None
    assert row_synced["home_q1"] == 28 and row_synced["went_ot"] == 1
    con.close()


def test_value_gates_injuries_results_and_db_backup(app, client):
    from app import store
    from app.analysis import value
    from app.db import get_db

    # 1. Anti-steam, unproven_league, and tail_odds discipline gates
    v_ok = value.evaluate_selection(0.60, 2.00, market_prob=0.50, sample_n=20, steam_pct=-1.5, league_proven=True, odds_window=(1.25, 4.00))
    assert v_ok["is_value"] is True and v_ok["kelly_frac"] > 0

    v_drift = value.evaluate_selection(0.60, 2.00, market_prob=0.50, sample_n=20, steam_pct=5.5, league_proven=True, odds_window=(1.25, 4.00))
    assert v_drift["anti_steam"] is True and v_drift["is_value"] is False and v_drift["kelly_frac"] == 0.0

    v_unp = value.evaluate_selection(0.60, 2.00, market_prob=0.50, sample_n=20, league_proven=False)
    assert v_unp["unproven_league"] is True and v_unp["is_value"] is False and v_unp["kelly_frac"] == 0.0

    v_tail = value.evaluate_selection(0.30, 4.80, market_prob=0.20, sample_n=20, odds_window=(1.25, 4.00))
    assert v_tail["tail_odds"] is True and v_tail["is_value"] is False

    # 2. ESPN injuries parser + /basketball/models warning display
    inj_payload = {
        "injuries": [{
            "displayName": "Boston Celtics",
            "injuries": [
                {"status": "Out", "athlete": {"displayName": "Jayson Tatum"}},
                {"status": "Probable", "athlete": {"displayName": "Jaylen Brown"}},
            ],
        }]
    }
    parsed_inj = bb_importer.parse_espn_injuries(inj_payload)
    assert parsed_inj == {"Boston Celtics": ["Jayson Tatum (Out)"]}

    with app.app_context():
        con = get_db()
        _seed_bb_season(con, "NBA", n_games=42)
        store.put_blob(con, "bb_injuries:NBA", "meta", parsed_inj, n=1, name="NBA injuries")

    bb_ev = _make_bb_event("sr:match:77099", "Boston Celtics", "Los Angeles Lakers", hours=18)
    bb_ev["markets"][0]["outcomes"] = [
        {"id": "4", "desc": "Home", "odds": "1.65", "probability": "0.58", "isActive": 1},
        {"id": "5", "desc": "Away", "odds": "2.40", "probability": "0.42", "isActive": 1},
    ]
    upload(client, json.dumps({
        "bizCode": 10000,
        "data": [{"id": "sr:tournament:132", "name": "NBA 26/27", "categoryName": "USA", "sportId": "sr:sport:2", "events": [bb_ev]}],
    }))
    m_html = client.get("/basketball/models?league=NBA&warmup=15").get_data(as_text=True)
    assert "Jayson Tatum (Out)" in m_html
    assert "Injury Hold" in m_html
    assert "v5 Calibration" in m_html

    # Override injury hold explicitly allows value flag again
    m_over = client.get("/basketball/models?league=NBA&warmup=15&ignore_injuries=1").get_data(as_text=True)
    assert "Injury Hold" not in m_over

    # 3. Finished Basketball event shows in /results/ & /results/settlement predictions-vs-reality
    ended_ev = _make_bb_event("sr:match:77100", "Miami Heat", "Phoenix Suns", hours=-4)
    ended_ev["matchStatus"] = "Ended"
    ended_ev["gameScore"] = ["30:25", "28:26", "26:24", "27:25"]
    ended_ev["setScore"] = "111:100"
    upload(client, json.dumps({"bizCode": 10000, "data": ended_ev}))
    res_html = client.get("/results/").get_data(as_text=True)
    assert "Miami Heat v Phoenix Suns" in res_html

    # 4. SQLite DB Backup + Restore round-trip
    bak = client.get("/import/backup")
    assert bak.status_code == 200
    assert bak.data.startswith(b"SQLite format 3\x00")
    import io as _io
    res_rst = client.post(
        "/import/restore",
        data={"db_file": (_io.BytesIO(bak.data), "codematch_backup.db")},
        content_type="multipart/form-data",
    )
    assert res_rst.status_code == 200 and "Database snapshot restored cleanly" in res_rst.get_data(as_text=True)

    # 5. v5 calibration helper (temperature scaling + dynamic blend weight)
    from app.analysis import v5_cal
    hist_overconf = [((0.92, 0.08), 0)] * 10 + [((0.92, 0.08), 1)] * 10
    t_fit = v5_cal.fit_temperature(hist_overconf)
    assert t_fit > 1.0  # softens overconfident 92% predictions when actual win rate is 50%
    scaled = v5_cal.apply_temp_scale((0.92, 0.08), t_fit)
    assert abs(sum(scaled) - 1.0) < 1e-5 and scaled[0] < 0.92
