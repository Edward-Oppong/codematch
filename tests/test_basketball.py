"""Tests for the Basketball Analysis section: ingestion, market modelling, Gaussian model, routes & settlement."""
import datetime
import json
import time

from conftest import future, upload

from app.analysis import basketball, basketball_model, picks, settle
from app.analysis.alternatives import alternatives
from app.sources.sportybet import parse, snippets


def _make_bb_event(event_id="sr:match:99001", home="Boston Celtics", away="Los Angeles Lakers",
                   tid="sr:tournament:132", tname="NBA 26/27", cat="USA", hours=24):
    start_ms = int((time.time() + hours * 3600) * 1000)
    return {
        "eventId": event_id,
        "homeTeamName": home,
        "awayTeamName": away,
        "estimateStartTime": start_ms,
        "sport": {
            "id": "sr:sport:2",
            "name": "Basketball",
            "category": {
                "id": "sr:category:15",
                "name": cat,
                "tournament": {"id": tid, "name": tname},
            },
        },
        "markets": [
            {
                "id": "219",
                "desc": "Winner (incl. overtime)",
                "specifier": "",
                "outcomes": [
                    {"id": "4", "desc": "Home", "odds": "1.45", "probability": "0.66", "isActive": 1},
                    {"id": "5", "desc": "Away", "odds": "2.75", "probability": "0.34", "isActive": 1},
                ],
            },
            {
                "id": "223",
                "desc": "Handicap (incl. overtime)",
                "specifier": "hcp=-5.5",
                "outcomes": [
                    {"id": "1714", "desc": "Home (-5.5)", "odds": "1.90", "probability": "0.50", "isActive": 1},
                    {"id": "1715", "desc": "Away (+5.5)", "odds": "1.90", "probability": "0.50", "isActive": 1},
                ],
            },
            {
                "id": "223",
                "desc": "Handicap (incl. overtime)",
                "specifier": "hcp=-2.5",
                "outcomes": [
                    {"id": "1714", "desc": "Home (-2.5)", "odds": "1.62", "probability": "0.59", "isActive": 1},
                    {"id": "1715", "desc": "Away (+2.5)", "odds": "2.25", "probability": "0.41", "isActive": 1},
                ],
            },
            {
                "id": "223",
                "desc": "Handicap (incl. overtime)",
                "specifier": "hcp=-5",
                "outcomes": [
                    {"id": "1714", "desc": "Home (-5)", "odds": "1.82", "probability": "0.52", "isActive": 1},
                    {"id": "1715", "desc": "Away (+5)", "odds": "1.98", "probability": "0.48", "isActive": 1},
                ],
            },
            {
                "id": "225",
                "desc": "Total (incl. overtime)",
                "specifier": "total=224.5",
                "outcomes": [
                    {"id": "12", "desc": "Over 224.5", "odds": "1.90", "probability": "0.50", "isActive": 1},
                    {"id": "13", "desc": "Under 224.5", "odds": "1.90", "probability": "0.50", "isActive": 1},
                ],
            },
            {
                "id": "225",
                "desc": "Total (incl. overtime)",
                "specifier": "total=218.5",
                "outcomes": [
                    {"id": "12", "desc": "Over 218.5", "odds": "1.52", "probability": "0.63", "isActive": 1},
                    {"id": "13", "desc": "Under 218.5", "odds": "2.48", "probability": "0.37", "isActive": 1},
                ],
            },
            {
                "id": "227",
                "desc": "Home Total (incl. overtime)",
                "specifier": "total=114.5",
                "outcomes": [
                    {"id": "12", "desc": "Over 114.5", "odds": "1.85", "probability": "0.51", "isActive": 1},
                    {"id": "13", "desc": "Under 114.5", "odds": "1.95", "probability": "0.49", "isActive": 1},
                ],
            },
            {
                "id": "228",
                "desc": "Away Total (incl. overtime)",
                "specifier": "total=109.5",
                "outcomes": [
                    {"id": "12", "desc": "Over 109.5", "odds": "1.88", "probability": "0.50", "isActive": 1},
                    {"id": "13", "desc": "Under 109.5", "odds": "1.92", "probability": "0.50", "isActive": 1},
                ],
            },
            {
                "id": "68",
                "desc": "1st half - Total",
                "specifier": "total=110.5",
                "outcomes": [
                    {"id": "12", "desc": "Over 110.5", "odds": "1.87", "probability": "0.50", "isActive": 1},
                    {"id": "13", "desc": "Under 110.5", "odds": "1.93", "probability": "0.50", "isActive": 1},
                ],
            },
            {
                "id": "236",
                "desc": "1st quarter - Over/Under",
                "specifier": "quarternr=1|total=55.5",
                "outcomes": [
                    {"id": "12", "desc": "Over 55.5", "odds": "1.86", "probability": "0.51", "isActive": 1},
                    {"id": "13", "desc": "Under 55.5", "odds": "1.94", "probability": "0.49", "isActive": 1},
                ],
            },
            {
                "id": "901001",
                "desc": "Player Points",
                "specifier": "",
                "outcomes": [
                    {"id": "1", "desc": "Jayson Tatum 25+", "odds": "1.70", "probability": "0.55", "isActive": 1},
                ],
            },
        ],
    }


def test_basketball_empty_pages_load(client):
    for url in (
        "/basketball/",
        "/basketball/?mode=screen",
        "/basketball/singles",
        "/basketball/games",
        "/basketball/steam",
        "/basketball/sr:tournament:132",
    ):
        r = client.get(url)
        assert r.status_code == 200, url


def test_outright_events_import_populates_basketball_leagues(client):
    outrights = {
        "bizCode": 10000,
        "message": "0#0",
        "data": [
            {
                "eventId": "sr:season:143460",
                "homeTeamName": None,
                "awayTeamName": None,
                "sport": {
                    "id": "sr:sport:2",
                    "name": "Basketball",
                    "category": {
                        "id": "sr:category:103",
                        "name": "International",
                        "tournament": {"id": "sr:tournament:138", "name": "Euroleague 26/27"},
                    },
                },
            },
            {
                "eventId": "sr:season:142074",
                "homeTeamName": None,
                "awayTeamName": None,
                "sport": {
                    "id": "sr:sport:2",
                    "name": "Basketball",
                    "category": {
                        "id": "sr:category:15",
                        "name": "USA",
                        "tournament": {"id": "sr:tournament:132", "name": "NBA 26/27"},
                    },
                },
            },
        ],
    }
    assert parse.classify(outrights) == "outrights"
    msg = upload(client, json.dumps(outrights))
    assert "Basketball outrights: saved 2 tournaments" in msg

    html = client.get("/basketball/").get_data(as_text=True)
    assert "Euroleague 26/27" in html and "NBA 26/27" in html

    old = client.get("/basketball/fetch?tid=sr:tournament:132")      # the console-code page is gone: it sends you back
    assert old.status_code == 302 and old.headers["Location"].endswith("/basketball/")

    q = client.post("/basketball/queue", data={"tid": "sr:tournament:132"})
    assert q.status_code == 200 and q.get_json()["n"] == 1


def test_basketball_directory_isolated_from_football(client):
    fb_dir = {
        "bizCode": 10000,
        "data": {"sportList": [{"id": "sr:sport:1", "categories": [
            {"name": "England", "eventSize": 10, "tournaments": [
                {"id": "sr:tournament:17", "name": "Premier League", "eventSize": 10, "categoryName": "England"}
            ]}
        ]}]},
    }
    bb_dir = {
        "bizCode": 10000,
        "data": {"sportList": [{"id": "sr:sport:2", "categories": [
            {"name": "USA", "eventSize": 8, "tournaments": [
                {"id": "sr:tournament:132", "name": "NBA 26/27", "eventSize": 8, "categoryName": "USA"}
            ]}
        ]}]},
    }
    assert "League directory saved (1 leagues)" in upload(client, json.dumps(fb_dir))
    assert "Basketball league directory saved (1 leagues)" in upload(client, json.dumps(bb_dir))

    fb_html = client.get("/leagues/").get_data(as_text=True)
    bb_html = client.get("/basketball/").get_data(as_text=True)
    assert "Premier League" in fb_html and "NBA 26/27" not in fb_html
    assert "NBA 26/27" in bb_html and "Premier League" not in bb_html


def test_basketball_markets_relations_and_gaussian_model():
    ev = _make_bb_event()
    lines = basketball.build_priced(ev, "lines")
    totals = basketball.build_priced(ev, "totals")
    halves = basketball.build_priced(ev, "halves")
    quarters = basketball.build_priced(ev, "quarters")

    assert "Winner (incl. OT): Home" in lines
    assert "Handicap (incl. OT): Home (-5.5)" in lines
    assert "Total (incl. OT): Over 224.5" in totals
    assert "1H Total: Over 110.5" in halves
    assert "1Q Total: Over 55.5" in quarters
    assert basketball.other_markets(ev)[0]["group"] == "Players"

    # Safer/Riskier alternatives: Home (-2.5) is safer than Home (-5.5), Winner (incl. OT): Home is safer than both
    safer, riskier = alternatives(lines, "Handicap (incl. OT): Home (-5.5)")
    safer_labels = {k for k, _ in safer}
    assert "Handicap (incl. OT): Home (-2.5)" in safer_labels
    assert "Winner (incl. OT): Home" in safer_labels

    # Totals relation & contradiction
    ov_lo = totals["Total (incl. OT): Over 218.5"]
    ov_hi = totals["Total (incl. OT): Over 224.5"]
    un_lo = totals["Total (incl. OT): Under 218.5"]
    assert basketball.covers(ov_lo, ov_hi)
    assert basketball.relation(ov_hi, un_lo) == "conflict"

    # Whole-point spread (-5) resolves conditional flag
    assert lines["Handicap (incl. OT): Home (-5)"].get("cond") is True  # -4.5 / -5.5 not present, cleanly flagged

    # Gaussian model fit
    all_picks = [{"label": k, "prob": v["prob"], "odds": v["odds"]} for k, v in {**lines, **totals}.items()]
    fit = basketball_model.fit_event(all_picks)
    assert fit is not None and fit["has_margin"] and fit["has_total"]
    assert 223.0 <= fit["mu_total"] <= 226.0
    assert fit["fair_spread_home"] < 0  # Home is favored
    p_ov = basketball_model.predict_label(fit, "Total (incl. OT): Over 218.5")
    assert p_ov is not None and 0.55 < p_ov < 0.75


def test_basketball_routes_end_to_end_and_football_isolation(client, arsenal):
    bb1 = _make_bb_event("sr:match:99001", "Boston Celtics", "Los Angeles Lakers", hours=24)
    bb2 = _make_bb_event("sr:match:99002", "Denver Nuggets", "Phoenix Suns", hours=28)
    bb_league = {
        "bizCode": 10000,
        "data": [{
            "id": "sr:tournament:132",
            "name": "NBA 26/27",
            "categoryName": "USA",
            "sportId": "sr:sport:2",
            "events": [bb1, bb2],
        }],
    }
    fb_ev = future(arsenal, hours=24)
    fb_league = {"bizCode": 10000, "data": [{"id": "sr:tournament:17", "name": "Premier League", "categoryName": "England", "events": [fb_ev]}]}

    assert "Basketball league NBA 26/27: saved 2 games" in upload(client, json.dumps(bb_league))
    assert "League Premier League: saved 1 games" in upload(client, json.dumps(fb_league))

    # Football scanner shows Arsenal, NOT Celtics
    fb_singles = client.get("/leagues/singles?minp=10&minret=80&dir=all").get_data(as_text=True)
    assert "Arsenal" in fb_singles and "Boston Celtics" not in fb_singles

    # Basketball scanner shows Celtics & Nuggets + Gaussian total badge, NOT Arsenal
    bb_singles = client.get("/basketball/singles?minp=10&minret=80&dir=all").get_data(as_text=True)
    assert "Boston Celtics v Los Angeles Lakers" in bb_singles
    assert "Denver Nuggets v Phoenix Suns" in bb_singles
    assert "224.5 pts" in bb_singles
    assert "Arsenal" not in bb_singles

    # Basketball index, screener, parlay, league, games, and game inspector
    d = datetime.datetime.fromtimestamp(bb1["estimateStartTime"] / 1000, datetime.timezone.utc).date().isoformat()
    idx_html = client.get(f"/basketball/?start={d}&end={d}&zone=low&upcoming=1").get_data(as_text=True)
    assert "Boston Celtics v Los Angeles Lakers" in idx_html

    scr_html = client.get(f"/basketball/?mode=screen&start={d}&end={d}").get_data(as_text=True)
    assert "Winner &amp; Moneyline" in scr_html and "Boston Celtics" in scr_html

    par = client.get("/basketball/parlay?target_odds=2.0")           # the parlay builder lives in Build a slip now
    assert par.status_code == 302 and "/build" in par.headers["Location"]

    lg_html = client.get("/basketball/sr:tournament:132").get_data(as_text=True)
    assert "Boston Celtics v Los Angeles Lakers" in lg_html and "1.45" in lg_html

    # Basketball games/steam vs Football games/steam isolation
    fb_games = client.get("/games/").get_data(as_text=True)
    assert "Arsenal" in fb_games and "Boston Celtics" not in fb_games
    bb_games = client.get("/basketball/games").get_data(as_text=True)
    assert "Boston Celtics" in bb_games and "Arsenal" not in bb_games

    game_html = client.get("/games/sr:match:99001?fam=lines&pick=Handicap+(incl.+OT)%3A+Home+(-5.5)").get_data(as_text=True)
    assert "Implied Gaussian Match Model" in game_html
    assert "Safer: does at least as well" in game_html
    assert "Winner (incl. OT): Home" in game_html


def test_basketball_final_score_and_settlement():
    ev = _make_bb_event()
    ev["matchStatus"] = "Ended"
    ev["gameScore"] = ["28:24", "27:26", "25:25", "24:29", "12:6"]  # tied 104-104 after Q4, 116-110 after OT
    ev["setScore"] = "116:110"
    score = parse.final_score(ev)
    assert score == (55, 50, 61, 60)  # 1H = 55:50, 2H incl OT = 61:60, total = 116:110

    assert settle.leg_status({"market_id": "219", "specifier": "", "pick": "Home", "match": "Boston Celtics v Los Angeles Lakers"}, score) == "won"
    assert settle.leg_status({"market_id": "223", "specifier": "hcp=-5.5", "pick": "Home (-5.5)", "match": "Boston Celtics v Los Angeles Lakers"}, score) == "won"
    assert settle.leg_status({"market_id": "225", "specifier": "total=224.5", "pick": "Over 224.5", "match": "Boston Celtics v Los Angeles Lakers"}, score) == "won"
    assert settle.leg_status({"market_id": "225", "specifier": "total=226", "pick": "Over 226", "match": "Boston Celtics v Los Angeles Lakers"}, score) == "void"
    assert settle.leg_status({"market_id": "68", "specifier": "total=110.5", "pick": "Under 110.5", "match": "Boston Celtics v Los Angeles Lakers"}, score) == "won"


def test_real_sportybet_quarter_and_special_markets():
    ev = _make_bb_event("sr:match:73263218", "Anadolu Efes SK", "Valencia Basket")
    ev["markets"].extend([
        {
            "id": "235", "specifier": "quarternr=1", "desc": "1st quarter - 1x2",
            "outcomes": [
                {"id": "1", "desc": "Home", "odds": "2.10", "probability": "0.4357", "isActive": 1},
                {"id": "2", "desc": "Draw", "odds": "15.00", "probability": "0.0570", "isActive": 1},
                {"id": "3", "desc": "Away", "odds": "1.83", "probability": "0.5073", "isActive": 1},
            ],
        },
        {
            "id": "302", "specifier": "quarternr=1", "desc": "1st quarter - draw no bet",
            "outcomes": [
                {"id": "4", "desc": "Home", "odds": "2.05", "probability": "0.4621", "isActive": 1},
                {"id": "5", "desc": "Away", "odds": "1.76", "probability": "0.5379", "isActive": 1},
            ],
        },
        {
            "id": "303", "specifier": "hcp=-1.5|quarternr=3", "desc": "3rd quarter - handicap",
            "outcomes": [
                {"id": "1714", "desc": "Home (-1.5)", "odds": "2.40", "probability": "0.3820", "isActive": 1},
                {"id": "1715", "desc": "Away (+1.5)", "odds": "1.53", "probability": "0.6180", "isActive": 1},
            ],
        },
        {
            "id": "304", "specifier": "quarternr=4", "desc": "4th quarter - odd/even",
            "outcomes": [
                {"id": "70", "desc": "Odd", "odds": "1.90", "probability": "0.5000", "isActive": 1},
                {"id": "72", "desc": "Even", "odds": "1.90", "probability": "0.5000", "isActive": 1},
            ],
        },
        {
            "id": "220", "specifier": "", "desc": "Will There be Overtime",
            "outcomes": [
                {"id": "74", "desc": "Yes", "odds": "10.50", "probability": "0.0656", "isActive": 1},
                {"id": "76", "desc": "No", "odds": "1.05", "probability": "0.9344", "isActive": 1},
            ],
        },
        {
            "id": "297", "specifier": "total=179", "desc": "Total (over-exact-under)",
            "outcomes": [
                {"id": "939", "desc": "Under 179", "odds": "1.86", "probability": "0.4849", "isActive": 1},
                {"id": "940", "desc": "Exact 179", "odds": "32.00", "probability": "0.0253", "isActive": 1},
                {"id": "941", "desc": "Over 179", "odds": "1.85", "probability": "0.4898", "isActive": 1},
            ],
        },
        {
            "id": "290", "specifier": "variant=sr:winning_margin_no_draw:11+", "desc": "Winning margin (incl. overtime)",
            "outcomes": [
                {"id": "137", "desc": "Home by 11+", "odds": "5.79", "probability": "0.1308", "isActive": 1},
                {"id": "139", "desc": "Home by 1-5", "odds": "4.82", "probability": "0.1586", "isActive": 1},
            ],
        },
    ])
    lines = basketball.build_priced(ev, "lines")
    totals = basketball.build_priced(ev, "totals")
    quarters = basketball.build_priced(ev, "quarters")

    assert "1Q 1X2: Home" in quarters
    assert "1Q Draw No Bet: Home" in quarters
    assert quarters["1Q Draw No Bet: Home"].get("push_prob") == 0.0570
    assert "3Q Handicap: Home (-1.5)" in quarters
    assert "4Q Odd/Even: Odd" in quarters
    assert "Overtime: Yes" in lines and "Overtime: No" in lines
    assert "Total (O/E/U): Exact 179" in totals
    assert "Winning Margin (incl. OT): Home by 11+" in lines
    assert basketball.covers(lines["Winner (incl. OT): Home"], lines["Winning Margin (incl. OT): Home by 11+"])
    assert basketball.relation(lines["Overtime: Yes"], lines["Overtime: No"]) == "conflict"


def test_basketball_stats_match_stats_and_bridge_queuing(app, client):
    from app.analysis import features
    from app.db import get_db
    from app.routes.bridge import _sr_add_for_event
    from app.sources.sportradar import parser as sr_parser

    match_stats_payload = {
        "queryUrl": "stats_match_stats/73263218",
        "doc": [{
            "event": "stats_match_stats",
            "data": {
                "match": {
                    "_id": 73263218,
                    "_sid": 2,
                    "_seasonid": 143460,
                    "_utid": 138,
                    "teams": {
                        "home": {"_id": 70436, "_sid": 2, "uid": 3515, "name": "Anadolu", "mediumname": "Anadolu Efes SK", "abbr": "EFS"},
                        "away": {"_id": 280289, "_sid": 2, "uid": 3545, "name": "Valencia", "mediumname": "Valencia Basket", "abbr": "VAL"},
                    },
                },
            },
        }],
    }
    assert sr_parser.classify(match_stats_payload) == "match_stats"
    msg = upload(client, json.dumps(match_stats_payload))
    assert "Anadolu Efes SK vs Valencia Basket" in msg

    ev_text = json.dumps({
        "bizCode": 10000,
        "data": {
            "eventId": "sr:match:73263218",
            "homeTeamName": "Anadolu Efes SK",
            "awayTeamName": "Valencia Basket",
            "markets": [],
        },
    })
    with app.app_context():
        con = get_db()
        # Before team_form_cache has these teams, event queues stats_match_stats/73263218
        q1 = _sr_add_for_event(con, ev_text, {"requests": [], "with_stats": True})
        assert any(r["url"].endswith("/stats_match_stats/73263218") and r["sr_gismo"] for r in q1)

        # When stats_match_stats arrives, bridge queues team_lastx, H2H, and season_livetable
        q2 = _sr_add_for_event(con, json.dumps(match_stats_payload), {"requests": []})
        urls = [r["url"] for r in q2]
        assert any(u.endswith("/stats_team_lastx/70436") for u in urls)
        assert any(u.endswith("/stats_team_lastx/280289") for u in urls)
        assert any(u.endswith("/stats_versus_recent/70436/280289") for u in urls)
        assert any(u.endswith("/season_livetable/143460") for u in urls)

        # Simulate team_form_cache stored under short Sportradar name "Anadolu" -> resolves for "Anadolu Efes SK"
        con.execute(
            "INSERT INTO team_form_cache (team_id, team_name, fetched_at, form_5, recent_json) VALUES (?, ?, ?, ?, ?)",
            (70436, "Anadolu", int(time.time()), 1.12, json.dumps([{"result": "W", "is_friendly": False}])),
        )
        con.commit()
        ctx = features.sportradar_match_context(con, "Anadolu Efes SK", "Valencia Basket")
        assert ctx["home"]["found"] is True
        assert ctx["home"]["form_5"] == 1.12
        assert ctx["home"]["recent_wdl"] == "W"


def test_bridge_key_pinned_proxyfix_and_basketball_redirect(app, client, monkeypatch):
    from app.routes import bridge
    from app.db import get_db

    # 1. CODEMATCH_BRIDGE_KEY stays identical across DB resets/refreshes
    monkeypatch.setenv("CODEMATCH_BRIDGE_KEY", "pinned-render-key-123")
    with app.app_context():
        assert bridge.key(get_db()) == "pinned-render-key-123"
    html = client.get("/import/", headers={"X-Forwarded-Proto": "https", "Host": "localhost"}).get_data(as_text=True)
    assert "pinned-render-key-123" in html
    assert "https%3A%2F%2Flocalhost%2F" in html or "https://localhost" in html or "https%3A//localhost" in html
    assert "Env-pinned key active" in html

    # 2. Basketball queue redirects to /basketball/singles when done
    q = client.post("/basketball/queue", data={"tid": "sr:tournament:132"}).get_json()
    with app.app_context():
        j = bridge._job(get_db())
        assert j["id"] == q["id"]
        j["status"] = "done"
        bridge._save(get_db(), j)
    st = client.get(f"/bridge/status?job={q['id']}").get_json()
    assert st["redirect_to"] == "/basketball/singles"


def test_mixed_football_basketball_combo_booking_code(client, arsenal):
    # Empty state loads cleanly
    r_empty = client.get("/codes/combo")
    assert r_empty.status_code == 200

    # Import Football + Basketball events
    bb = _make_bb_event("sr:match:99011", "Boston Celtics", "Miami Heat", hours=24)
    bb_league = {
        "bizCode": 10000,
        "data": [{
            "id": "sr:tournament:132",
            "name": "NBA 26/27",
            "categoryName": "USA",
            "sportId": "sr:sport:2",
            "events": [bb],
        }],
    }
    fb_ev = future(arsenal, hours=24)
    fb_league = {
        "bizCode": 10000,
        "data": [{
            "id": "sr:tournament:17",
            "name": "Premier League",
            "categoryName": "England",
            "events": [fb_ev],
        }],
    }
    upload(client, json.dumps(bb_league))
    upload(client, json.dumps(fb_league))

    html = client.get("/codes/combo?target_odds=2.0&min_chance=30&mix=balanced&dir=all").get_data(as_text=True)
    assert "Mixed Football + Basketball Booking Code" in html
    assert "Boston Celtics v Miami Heat" in html
    assert "Arsenal" in html
    assert "🏀 BB" in html and "⚽ FB" in html

    # Combine one FB selection and one BB selection into ONE booking code request
    fb_sel = json.dumps({"eventId": fb_ev["eventId"], "marketId": "18", "specifier": "total=2.5", "outcomeId": "12"})
    bb_sel = json.dumps({"eventId": "sr:match:99011", "marketId": "219", "specifier": "", "outcomeId": "4"})
    res = client.post("/codes/make", data={"sel": [fb_sel, bb_sel]})
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["codes"] == 1
    assert payload["n"] >= 3  # 2 refreshed games + 1 combined orders/share make request



