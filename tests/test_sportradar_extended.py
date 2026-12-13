"""Tests for extended Sportradar endpoints (Corners, Bookings, Discipline, Scoring, Top Scorers, Confirmed Squads, and Live Telemetry)."""
import json
import time
from conftest import future, upload


def test_extended_sportradar_parsers_import_reasoning_and_live_ui(app, client, arsenal):
    from app.db import get_db
    from app.analysis import features, poisson, reasoning
    from app.routes.bridge import _sr_add_for_event

    # 1. Import an upcoming/live-window Arsenal fixture so /games/<eid> and /games/live have a match row
    ev = future(arsenal, hours=0.5)
    ev["eventId"] = "sr:match:72221476"
    ev["homeTeamName"] = "Arsenal"
    ev["awayTeamName"] = "Bournemouth"
    ev["estimateStartTime"] = int(time.time() * 1000) - 900_000  # 15m into match (live window)
    upload(client, json.dumps({"bizCode": 10000, "data": ev}))

    # 2. Seed team_form_cache IDs (Arsenal=42, Bournemouth=60) + usual lineup with regular high-minute player
    with app.app_context():
        con = get_db()
        now = int(time.time())
        for tid, tname in ((42, "Arsenal"), (60, "Bournemouth")):
            con.execute(
                "INSERT OR REPLACE INTO team_form_cache (team_id, team_name, fetched_at, form_5, recent_json) VALUES (?, ?, ?, ?, ?)",
                (tid, tname, now, 1.15 if tid == 42 else 0.92, json.dumps([{"result": "W", "gf": 2, "ga": 1, "is_friendly": False}])),
            )
        con.commit()

    # 3. Upload all newly discovered Sportradar payloads
    payloads = [
        # Season uniqueteamstats (corners, cards, shots, possession)
        {
            "queryUrl": "stats_season_uniqueteamstats/140756",
            "doc": [{"data": {"stats": {"uniqueteams": {
                "42": {
                    "uniqueteam": {"_id": 42, "name": "Arsenal", "abbr": "ARS"},
                    "matches": {"total": 14}, "corner_kicks": {"average": 7.2},
                    "yellow_cards": {"average": 1.9}, "red_cards": {"average": 0.07},
                    "cards_given": {"average": 2.0}, "shots_on_goal": {"average": 6.1},
                    "shots_off_goal": {"average": 5.4}, "shots_blocked": {"average": 3.5},
                    "ball_possession": {"average": 62.0}, "freekicks": {"average": 12.1},
                    "offside": {"average": 2.1}, "goals_scored": {"average": 2.1},
                    "goals_conceded": {"average": 0.9}, "clean_sheet": {"total": 6},
                },
                "60": {
                    "uniqueteam": {"_id": 60, "name": "Bournemouth", "abbr": "BOU"},
                    "matches": {"total": 14}, "corner_kicks": {"average": 5.6},
                    "yellow_cards": {"average": 2.4}, "red_cards": {"average": 0.0},
                    "cards_given": {"average": 2.4}, "shots_on_goal": {"average": 4.2},
                    "shots_off_goal": {"average": 4.8}, "shots_blocked": {"average": 2.9},
                    "ball_possession": {"average": 47.0}, "freekicks": {"average": 11.4},
                    "offside": {"average": 1.8}, "goals_scored": {"average": 1.4},
                    "goals_conceded": {"average": 1.6}, "clean_sheet": {"total": 3},
                },
            }}}}],
        },
        # Season over/under
        {
            "queryUrl": "stats_season_overunder/140756",
            "doc": [{"data": {"stats": {"42": {"winrate": {"ft": 0.71, "p1": 0.50}}, "60": {"winrate": {"ft": 0.36, "p1": 0.28}}}}}],
        },
        # Season topgoals
        {
            "queryUrl": "stats_season_topgoals/140756",
            "doc": [{"data": {"players": [
                {"player": {"_id": 5001, "name": "Saka, Bukayo", "position": "F"},
                 "teams": {"42": {"goals": 9, "penalties": 2, "matches": 14, "minutes_played": 1200, "first_goals": 4}}},
            ]}}],
        },
        # Team disciplinary (Home/Away split)
        {
            "queryUrl": "stats_season_teamdisciplinary/140756/42",
            "doc": [{"data": {"stats": {
                "totalmatches": {"total": 14, "home": 7, "away": 7},
                "yellowcardsaverage": {"total": 1.9, "home": 1.7, "away": 2.1},
                "redcardsaverage": {"total": 0.07, "home": 0.0, "away": 0.14},
                "yellowredcardsaverage": {"total": 0.0, "home": 0.0, "away": 0.0},
                "penaltiesawardedagainstaverage": {"total": 0.07, "home": 0.0, "away": 0.14},
            }}}],
        },
        {
            "queryUrl": "stats_season_teamdisciplinary/140756/60",
            "doc": [{"data": {"stats": {
                "totalmatches": {"total": 14, "home": 7, "away": 7},
                "yellowcardsaverage": {"total": 2.4, "home": 2.1, "away": 2.7},
                "redcardsaverage": {"total": 0.0, "home": 0.0, "away": 0.0},
                "yellowredcardsaverage": {"total": 0.0, "home": 0.0, "away": 0.0},
                "penaltiesawardedagainstaverage": {"total": 0.14, "home": 0.1, "away": 0.18},
            }}}],
        },
        # Team scoringconceding
        {
            "queryUrl": "stats_season_teamscoringconceding/140756/42/-1",
            "doc": [{"data": {"stats": {"scoring": {"scoringathalftime": {"total": 10}}, "conceding": {"cleansheets": {"total": 6}}}}}],
        },
        # Match info (referee) & Fun facts
        {
            "queryUrl": "match_info/72221476",
            "doc": [{"data": {
                "match": {"_id": 72221476, "coverage": {"lineup": 1, "injuries": 1}, "cards": {}},
                "referee": {"_id": 79884, "name": "Madley, Andrew", "nationality": {"name": "England"}},
                "manager": {"home": {"name": "Arteta, Mikel"}, "away": {"name": "Iraola, Andoni"}},
                "stadium": {"name": "Emirates Stadium"},
            }}],
        },
        {
            "queryUrl": "match_funfacts/72221476",
            "doc": [{"data": {"funfacts": ["Arsenal have averaged 7.2 corners per match at home."]}}],
        },
        # Confirmed squads: deliberately omit top scorer Saka (5001) from Home starting XI!
        {
            "queryUrl": "match_squads/72221476",
            "doc": [{"data": {
                "match": {"_id": 72221476},
                "home": {"startinglineup": [{"playerid": 9000 + i, "playername": f"Player {i}"} for i in range(11)], "substitutes": []},
                "away": {"startinglineup": [{"playerid": 8000 + i, "playername": f"Away {i}"} for i in range(11)], "substitutes": []},
                "players": {},
            }}],
        },
        # Live detailsextended, timeline, situation
        {
            "queryUrl": "match_detailsextended/72221476",
            "doc": [{"data": {"values": {
                "124": {"name": "Corner kicks", "value": {"home": 6, "away": 1}},
                "40": {"name": "Yellow cards", "value": {"home": 1, "away": 2}},
                "50": {"name": "Red cards", "value": {"home": 0, "away": 0}},
                "125": {"name": "Shots on target", "value": {"home": 5, "away": 1}},
                "129": {"name": "Fouls", "value": {"home": 4, "away": 7}},
                "1029": {"name": "Dangerous Attack", "value": {"home": 64, "away": 36}},
            }}}],
        },
        {
            "queryUrl": "match_timeline/72221476",
            "doc": [{"data": {"match": {"_id": 72221476, "timeinfo": {"played": 58}}, "events": [
                {"_id": 1, "type": "corner", "name": "Corner", "time": 55, "team": "home"},
                {"_id": 2, "type": "card", "name": "Yellow card", "card": "yellow", "time": 57, "team": "away"},
            ]}}],
        },
        {
            "queryUrl": "stats_match_situation/72221476",
            "doc": [{"data": {"data": [
                {"time": 58, "home": {"attackcount": 14, "dangerouscount": 9}, "away": {"attackcount": 5, "dangerouscount": 2}},
            ]}}],
        },
    ]
    for p in payloads:
        msg = upload(client, json.dumps(p))
        assert "saved" in msg.lower(), p.get("queryUrl")

    with app.app_context():
        con = get_db()
        ctx = features.sportradar_match_context(con, "Arsenal", "Bournemouth", sport_id="sr:sport:1", event_id="sr:match:72221476")
        assert ctx["home"]["season_stats"]["corner_kicks_avg"] == 7.2
        assert ctx["away"]["discipline"]["yellow_avg"]["away"] == 2.7
        assert ctx["home"]["top_scorers"][0]["name"] == "Saka, Bukayo"
        assert ctx["match_intel"]["referee"]["name"] == "Madley, Andrew"
        assert ctx["match_intel"]["live"]["corners"] == {"home": 6.0, "away": 1.0}
        assert any(m["name"] == "Saka, Bukayo" for m in ctx["match_intel"]["missing_stars"]["home"])

        # Test bridge auto-queuing includes new season & live URLs when cache absent
        ms_new = {
            "queryUrl": "stats_match_stats/999002",
            "doc": [{"event": "stats_match_stats", "data": {"match": {"_id": 999002, "_sid": 1, "_seasonid": 555000, "teams": {
                "home": {"_id": 701, "name": "TeamX", "mediumname": "TeamX"},
                "away": {"_id": 702, "name": "TeamY", "mediumname": "TeamY"},
            }}}}],
        }
        q = _sr_add_for_event(con, json.dumps(ms_new), {"requests": []})
        urls = [r["url"] for r in q]
        assert any(u.endswith("/stats_season_uniqueteamstats/555000") for u in urls)
        assert any(u.endswith("/stats_season_overunder/555000") for u in urls)
        assert any(u.endswith("/stats_season_topgoals/555000") for u in urls)
        assert any(u.endswith("/stats_season_teamdisciplinary/555000/701") for u in urls)
        assert any(u.endswith("/match_info/999002") for u in urls)
        assert any(u.endswith("/match_funfacts/999002") for u in urls)

        # Corners & Bookings Poisson reasoning + Confirmed XI alert
        priced = {
            "1X2: Home": {"odds": 1.45, "prob": 0.66, "ret": 0.957, "family": "goals", "mid": "1", "spec": "", "oid": "1", "push": 0},
            "1X2: Draw": {"odds": 4.40, "prob": 0.21, "ret": 0.924, "family": "goals", "mid": "1", "spec": "", "oid": "2", "push": 0},
            "1X2: Away": {"odds": 6.80, "prob": 0.14, "ret": 0.952, "family": "goals", "mid": "1", "spec": "", "oid": "3", "push": 0},
            "Total: Over 2.5": {"odds": 1.65, "prob": 0.58, "ret": 0.957, "family": "goals", "mid": "18", "spec": "total=2.5", "oid": "12", "push": 0},
            "Total: Under 2.5": {"odds": 2.20, "prob": 0.43, "ret": 0.946, "family": "goals", "mid": "18", "spec": "total=2.5", "oid": "13", "push": 0},
            "Corners 1X2: Home": {"odds": 1.55, "prob": 0.61, "ret": 0.945, "family": "corners", "mid": "162", "spec": "", "oid": "1", "push": 0},
            "Corners 1X2: Draw": {"odds": 6.50, "prob": 0.14, "ret": 0.910, "family": "corners", "mid": "162", "spec": "", "oid": "2", "push": 0},
            "Corners 1X2: Away": {"odds": 3.40, "prob": 0.27, "ret": 0.918, "family": "corners", "mid": "162", "spec": "", "oid": "3", "push": 0},
            "Total Corners: Over 9.5": {"odds": 1.85, "prob": 0.52, "ret": 0.962, "family": "corners", "mid": "166", "spec": "total=9.5", "oid": "12", "push": 0},
            "Total Corners: Under 9.5": {"odds": 1.92, "prob": 0.50, "ret": 0.960, "family": "corners", "mid": "166", "spec": "total=9.5", "oid": "13", "push": 0},
            "Bookings 1X2: Home": {"odds": 2.75, "prob": 0.34, "ret": 0.935, "family": "bookings", "mid": "136", "spec": "", "oid": "1", "push": 0},
            "Bookings 1X2: Draw": {"odds": 3.50, "prob": 0.26, "ret": 0.910, "family": "bookings", "mid": "136", "spec": "", "oid": "2", "push": 0},
            "Bookings 1X2: Away": {"odds": 2.25, "prob": 0.42, "ret": 0.945, "family": "bookings", "mid": "136", "spec": "", "oid": "3", "push": 0},
            "Total Bookings: Over 3.5": {"odds": 1.85, "prob": 0.52, "ret": 0.962, "family": "bookings", "mid": "139", "spec": "total=3.5", "oid": "12", "push": 0},
            "Total Bookings: Under 3.5": {"odds": 1.92, "prob": 0.50, "ret": 0.960, "family": "bookings", "mid": "139", "spec": "total=3.5", "oid": "13", "push": 0},
        }
        c_fit = poisson.fit_count_market([{"label": k, **v} for k, v in priced.items()], family="corners")
        assert c_fit is not None and c_fit["total"] > 7.5
        res = reasoning.reason_match(priced, sr_ctx=ctx, event_id="sr:match:72221476")
        assert res["ctx"]["corners_fit"]["stat"]["total"] >= 11.5
        assert res["ctx"]["bookings_fit"]["stat"]["total"] >= 4.0
        assert any("High corner pace" in p for p in res["by_label"]["Total Corners: Over 9.5"]["pros"])
        assert any("High card tempo" in p and "Madley" in p for p in res["by_label"]["Total Bookings: Over 3.5"]["pros"])
        assert any("Saka" in c for c in res["by_label"]["1X2: Home"]["cons"])

    # 4. Verify /games/live and /games/<eid> render all telemetry cleanly
    live_html = client.get("/games/live").get_data(as_text=True)
    assert "Live In-Play Telemetry" in live_html
    assert "6 – 1" in live_html
    assert "1 – 2Y" in live_html
    assert "Madley, Andrew" in live_html
    assert "Saka, Bukayo" in live_html

    game_html = client.get("/games/sr:match:72221476").get_data(as_text=True)
    assert "Avg Corners" in game_html
    assert "Confirmed XI Alert" in game_html
    assert "LIVE Corners" in game_html
    assert "Arsenal have averaged 7.2 corners" in game_html
