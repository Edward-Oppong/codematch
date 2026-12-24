"""Tests for Sportradar GISMO stats parsing, DB caching, DC form blending, and UI."""
import json
import time

from app import create_app
from app.analysis import dc_model, features
from app.db import connect
from app.sources.sportradar import parser as sr_parser
from app.sources.sportybet import importer, snippets


SAMPLE_LASTX = {
    "queryUrl": "stats_team_lastx/44",
    "doc": [
        {
            "event": "stats_team_lastx",
            "data": {
                "team": {"_id": 44, "name": "Liverpool", "mediumname": "Liverpool FC"},
                "tournaments": {
                    "1": {"_id": 1, "name": "Premier League", "friendly": False},
                    "86": {"_id": 86, "name": "Club Friendly Games", "friendly": True},
                },
                "matches": [
                    {
                        "_id": 72221404,
                        "_tid": 1,
                        "teams": {
                            "home": {"uid": 44, "name": "Liverpool"},
                            "away": {"uid": 35, "name": "Manchester United"},
                        },
                        "periods": {"ft": {"home": 4, "away": 0}},
                        "result": {"home": 4, "away": 0, "winner": "home"},
                        "time": {"uts": 1795365000},
                        "form": [
                            {
                                "uniqueteamid": "44",
                                "form": {
                                    "total": {"3": "1.18", "5": "1.07", "7": "1.01"}
                                },
                            }
                        ],
                    },
                    {
                        "_id": 71943150,
                        "_tid": 86,
                        "teams": {
                            "home": {"uid": 44, "name": "Liverpool"},
                            "away": {"uid": 1653, "name": "Monaco"},
                        },
                        "periods": {"ft": {"home": 2, "away": 3}},
                        "result": {"home": 2, "away": 3, "winner": "away"},
                        "time": {"uts": 1786282200},
                    },
                ],
            },
        }
    ],
}

SAMPLE_H2H = {
    "queryUrl": "stats_versus_recent/44/35",
    "doc": [
        {
            "event": "stats_versus_recent",
            "data": {
                "matches": [
                    {
                        "_id": 1001,
                        "teams": {"home": {"name": "Liverpool"}, "away": {"name": "Manchester United"}},
                        "periods": {"ft": {"home": 4, "away": 0}},
                        "result": {"winner": "home"},
                        "time": {"uts": 1795365000},
                    },
                    {
                        "_id": 1002,
                        "teams": {"home": {"name": "Manchester United"}, "away": {"name": "Liverpool"}},
                        "periods": {"ft": {"home": 1, "away": 1}},
                        "result": {"winner": None},
                        "time": {"uts": 1780000000},
                    },
                ]
            },
        }
    ],
}

SAMPLE_STANDINGS = {
    "queryUrl": "stats_season_standings/140756",
    "doc": [
        {
            "event": "stats_season_standings",
            "data": {
                "tables": [
                    {
                        "rows": [
                            {
                                "pos": 1,
                                "team": {"name": "Liverpool"},
                                "played": 11,
                                "won": 8,
                                "drawn": 2,
                                "lost": 1,
                                "goals_for": 24,
                                "goals_against": 9,
                                "goal_diff": 15,
                                "points": 26,
                            },
                            {
                                "pos": 6,
                                "team": {"name": "Manchester United"},
                                "played": 11,
                                "won": 5,
                                "drawn": 3,
                                "lost": 3,
                                "goals_for": 16,
                                "goals_against": 14,
                                "goal_diff": 2,
                                "points": 18,
                            },
                        ]
                    }
                ]
            },
        }
    ],
}


def test_sportradar_parsers_and_import(tmp_path):
    assert sr_parser.classify(SAMPLE_LASTX) == "team_lastx"
    assert sr_parser.classify(SAMPLE_H2H) == "h2h"
    assert sr_parser.classify(SAMPLE_STANDINGS) == "standings"

    con = connect(str(tmp_path / "sr.db"))
    payload = "\n".join([json.dumps(SAMPLE_LASTX), json.dumps(SAMPLE_H2H), json.dumps(SAMPLE_STANDINGS)])
    msgs = importer.import_text(con, payload)
    assert all(ok for ok, _ in msgs), msgs
    assert len(msgs) == 3

    ctx = features.sportradar_match_context(con, "Liverpool", "Manchester United")
    assert ctx["home"]["found"] is True
    assert ctx["home"]["form_5"] == 1.07
    assert ctx["home"]["recent_wdl"] == "W"  # friendly excluded from WDL
    assert ctx["home"]["league_pos"] == 1
    assert ctx["away"]["league_pos"] == 6
    assert ctx["h2h_summary"] == {"home_wins": 1, "draws": 1, "away_wins": 0, "total": 2}
    con.close()


def test_dc_form5_adjustment_capped(tmp_path):
    con = connect(str(tmp_path / "dc.db"))
    model = {
        "league_code": "E0",
        "before_date": "2026-11-29",
        "n_matches": 50,
        "mu_h": 1.5,
        "mu_a": 1.2,
        "att": {"Liverpool": 1.2, "Manchester United": 1.0},
        "def": {"Liverpool": 0.9, "Manchester United": 1.1},
        "team_counts": {"Liverpool": 10, "Manchester United": 10},
    }
    base = dc_model.predict_fit(model, "Liverpool", "Manchester United", con=con)
    boosted = dc_model.predict_fit(
        model, "Liverpool", "Manchester United", con=con, home_form5=1.25, away_form5=0.80
    )
    assert boosted["lh"] > base["lh"]
    assert boosted["la"] < base["la"]
    # Extreme values are clamped to [0.75, 1.30]
    extreme = dc_model.predict_fit(
        model, "Liverpool", "Manchester United", con=con, home_form5=5.0, away_form5=0.1
    )
    capped = dc_model.predict_fit(
        model, "Liverpool", "Manchester United", con=con, home_form5=1.30, away_form5=0.75
    )
    assert extreme == capped
    con.close()


def test_sportradar_snippets_and_game_route(tmp_path):
    s1 = snippets.sportradar_team_stats_snippet([44, 35], "exp=1~hmac=abc")
    assert "stats_team_lastx/44?T=exp=1~hmac=abc" in s1
    s2 = snippets.sportradar_auto_snippet()
    assert "lmt.fn.sportradar.com" in s2

    app = create_app({"TESTING": True, "DB_PATH": str(tmp_path / "web.db")})
    with app.app_context():
        from app.db import get_db
        con = get_db()
        importer.import_text(con, json.dumps(SAMPLE_LASTX))
        importer.import_text(con, json.dumps(SAMPLE_STANDINGS))
        con.execute(
            """INSERT INTO events(event_id, tournament_id, tournament, category, home, away, start_ms, n_markets, saved_at, body)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "sr:match:999", "sr:tournament:17", "Premier League", "England",
                "Liverpool", "Manchester United", int(time.time() * 1000) + 86400000,
                120, int(time.time()), json.dumps({
                    "eventId": "sr:match:999",
                    "homeTeamName": "Liverpool",
                    "awayTeamName": "Manchester United",
                    "markets": [],
                }),
            ),
        )
        con.commit()

    client = app.test_client()
    resp = client.get("/games/sr:match:999")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    assert "Recent Form, Standings &amp; Match Intel" in html
    assert "Form5: 1.07" in html
    assert "(#1)" in html


def test_season_livetable_real_format(tmp_path):
    livetable = {
        "queryUrl": "season_livetable/140756",
        "doc": [
            {
                "event": "season_livetable",
                "data": {
                    "tables": [
                        {
                            "tablerows": [
                                {
                                    "pos": 1,
                                    "total": 11,
                                    "winTotal": 9,
                                    "drawTotal": 1,
                                    "lossTotal": 1,
                                    "goalsForTotal": 17,
                                    "goalsAgainstTotal": 7,
                                    "goalDiffTotal": 10,
                                    "pointsTotal": 28,
                                    "team": {"name": "Arsenal", "mediumname": "Arsenal FC"},
                                },
                                {
                                    "pos": 4,
                                    "posHome": 12,
                                    "posAway": 1,
                                    "total": 11,
                                    "home": 6,
                                    "away": 5,
                                    "winTotal": 6,
                                    "drawTotal": 3,
                                    "lossTotal": 2,
                                    "goalsForTotal": 18,
                                    "goalsAgainstTotal": 10,
                                    "goalsForHome": 8,
                                    "goalsAgainstHome": 6,
                                    "goalsForAway": 10,
                                    "goalsAgainstAway": 4,
                                    "goalDiffTotal": 8,
                                    "pointsTotal": 21,
                                    "pointsHome": 8,
                                    "pointsAway": 13,
                                    "team": {"name": "Liverpool", "mediumname": "Liverpool FC"},
                                },
                            ]
                        }
                    ]
                },
            }
        ],
    }
    assert sr_parser.classify(livetable) == "standings"
    rows = sr_parser.parse_standings(livetable)
    assert len(rows) == 2
    assert rows[0]["team_name"] == "Arsenal"
    assert rows[0]["pos"] == 1
    assert rows[0]["played"] == 11
    assert rows[0]["won"] == 9
    assert rows[0]["points"] == 28
    assert rows[1]["team_name"] == "Liverpool"
    assert rows[1]["pos"] == 4
    assert rows[1]["pos_home"] == 12
    assert rows[1]["pos_away"] == 1
    assert rows[1]["gf_home"] == 8
    assert rows[1]["ga_home"] == 6
    assert rows[1]["points_home"] == 8
    assert rows[1]["points_away"] == 13

    con = connect(str(tmp_path / "lt.db"))
    msgs = importer.import_text(con, json.dumps(livetable))
    assert msgs[0][0] is True
    assert features.league_position(con, "Arsenal") == 1
    assert features.league_position(con, "Liverpool") == 4
    ctx = features.sportradar_match_context(con, "Liverpool", "Arsenal")
    assert ctx["home"]["standing"]["pos_home"] == 12
    assert ctx["home"]["standing"]["gf_home"] == 8
    con.close()


def test_dc_standings_fallback_for_sparse_team(tmp_path):
    con = connect(str(tmp_path / "fb.db"))
    model = {
        "league_code": "E0",
        "before_date": "2026-11-29",
        "n_matches": 50,
        "mu_h": 1.4,
        "mu_a": 1.1,
        "att": {"Arsenal": 1.3},
        "def": {"Arsenal": 0.8},
        "team_counts": {"Arsenal": 15},  # PromotedTeam has 0 historical matches
    }
    base = dc_model.predict_lambdas(model, "PromotedTeam", "Arsenal", con=con)
    # High-scoring home standing for PromotedTeam should raise lh vs default 1.0
    strong_home = {"played_home": 6, "gf_home": 15, "ga_home": 3}
    with_fb = dc_model.predict_lambdas(
        model, "PromotedTeam", "Arsenal", con=con, home_standing=strong_home
    )
    assert with_fb[0] > base[0]
    assert with_fb[1] < base[1]

    # Existing team with >= 5 historical matches ignores standing fallback
    arsenal_fb = dc_model.predict_lambdas(
        model, "Arsenal", "PromotedTeam", con=con, home_standing={"played_home": 6, "gf_home": 1, "ga_home": 20}
    )
    arsenal_base = dc_model.predict_lambdas(model, "Arsenal", "PromotedTeam", con=con)
    assert arsenal_fb == arsenal_base
    con.close()


def test_sr_singles_signal_bounded():
    from app.routes.leagues import _sr_singles_signal
    ctx = {
        "home": {"form_5": 1.25, "standing": {"pos_home": 2, "played_home": 6, "gf_home": 14, "ga_home": 6}},
        "away": {"form_5": 0.80, "standing": {"pos_away": 16, "played_away": 6, "gf_away": 5, "ga_away": 14}},
    }
    sig_home = _sr_singles_signal(ctx, "1X2: Home")
    sig_away = _sr_singles_signal(ctx, "1X2: Away")
    sig_over = _sr_singles_signal(ctx, "Total: Over 2.5")
    assert 0.0 < sig_home <= 0.03
    assert -0.03 <= sig_away < 0.0
    assert 0.0 < sig_over <= 0.03


def test_bookmarklet_v4_and_sidebar_links(tmp_path):
    assert snippets.BUTTON_VERSION == "6"
    bm = snippets.BOOKMARKLET
    assert "lmt.fn.sportradar.com" in bm
    assert "season_livetable" in bm
    assert "sr_gismo" in bm
    assert "sr_token" in bm

    app = create_app({"TESTING": True, "DB_PATH": str(tmp_path / "nav.db")})
    with app.app_context():
        from app.db import get_db
        con = get_db()
        con.execute(
            """INSERT INTO events(event_id, tournament_id, tournament, category, home, away, start_ms, n_markets, saved_at, body)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "sr:match:998", "sr:tournament:17", "Premier League", "England",
                "Liverpool", "Arsenal", int(time.time() * 1000) + 86400000,
                50, int(time.time()), json.dumps({
                    "eventId": "sr:match:998",
                    "homeTeamName": "Liverpool",
                    "awayTeamName": "Arsenal",
                    "markets": [],
                }),
            ),
        )
        con.commit()
    client = app.test_client()
    client.post("/advanced", data={"on": "1"})        # the detailed pages are listed once switched on
    resp = client.get("/leagues/")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    assert "Value Singles" in html
    assert "Football</a>" in html and "Basketball</a>" in html
    assert "No Unders (Overs, DC &amp; 1X2)" in html


def test_bridge_auto_queues_stale_sportradar_form(tmp_path):
    from app.routes.bridge import _sr_add_for_event
    con = connect(str(tmp_path / "sr_add.db"))
    now = int(time.time())
    # Liverpool stale (2 days old), Arsenal fresh (1 hour old)
    con.execute(
        "INSERT INTO team_form_cache (team_id, team_name, fetched_at, form_5) VALUES (?, ?, ?, ?)",
        (44, "Liverpool", now - 2 * 86400, 1.07),
    )
    con.execute(
        "INSERT INTO team_form_cache (team_id, team_name, fetched_at, form_5) VALUES (?, ?, ?, ?)",
        (42, "Arsenal", now - 3600, 1.15),
    )
    con.commit()

    ev_text = json.dumps({
        "bizCode": 10000,
        "data": {
            "eventId": "sr:match:12345",
            "homeTeamName": "Liverpool",
            "awayTeamName": "Arsenal",
            "markets": [],
        },
    })
    add = _sr_add_for_event(con, ev_text, {"requests": [], "with_stats": True})
    assert len(add) == 1
    assert add[0]["sr_gismo"] is True
    assert add[0]["url"].endswith("/stats_team_lastx/44")
    assert add[0]["label"] == "form: Liverpool"

    # Already queued URL is not duplicated
    add2 = _sr_add_for_event(con, ev_text, {"requests": [{"url": add[0]["url"]}], "with_stats": True})
    assert add2 == []
    con.close()


def test_bridge_auto_queues_sportradar_for_league_and_caches_token(app, client):
    import re
    from urllib.parse import unquote
    from app.db import get_db
    from app.routes.bridge import _sr_add_for_event

    now_ms = int(time.time() * 1000)
    league_payload = {
        "bizCode": 10000,
        "data": [{
            "id": "sr:tournament:17",
            "name": "Premier League",
            "events": [
                {
                    "eventId": "sr:match:72221292",
                    "homeTeamName": "Arsenal",
                    "awayTeamName": "Leeds United",
                    "estimateStartTime": now_ms + 3600_000,
                    "markets": [],
                },
                {
                    "eventId": "sr:match:72221299",
                    "homeTeamName": "Chelsea",
                    "awayTeamName": "Everton",
                    "estimateStartTime": now_ms + 7200_000,
                    "markets": [],
                },
            ],
        }],
    }
    with app.app_context():
        con = get_db()
        add = _sr_add_for_event(con, json.dumps(league_payload), {"requests": [], "with_stats": True})
        urls = [r["url"] for r in add]
        assert any(u.endswith("/stats_match_stats/72221292") for u in urls)
        assert any(u.endswith("/stats_match_stats/72221299") for u in urls)
        assert all(r["sr_gismo"] is True for r in add)

    # Verify bridge shares valid sr_token across separate jobs
    html = client.get("/import/").get_data(as_text=True)
    href = re.search(r'class="bookmark" href="([^"]+)"', html).group(1)
    code = unquote(href.replace("&amp;", "&").replace("&#34;", '"'))
    k = re.search(r'K="([^"]+)"', code).group(1)
    sb = {"Origin": "https://www.sportybet.com"}

    tok = f"exp={int(time.time()) + 600}~hmac=deadbeef"
    j1 = client.post("/bridge/queue", json={"label": "g1", "requests": [{"label": "g1", "url": "https://www.sportybet.com/api/gh/factsCenter/event?eventId=1"}]}).get_json()
    r1 = client.get(f"/bridge/job?v=6&k={k}&srt={tok}", headers=sb).get_json()
    assert r1["sr_token"] == tok

    j2 = client.post("/bridge/queue", json={"label": "lg", "requests": [{"label": "lg", "url": "https://www.sportybet.com/api/gh/factsCenter/pcEvents"}]}).get_json()
    r2 = client.get(f"/bridge/job?v=6&k={k}", headers=sb).get_json()
    assert r2["sr_token"] == tok

    # Posting a league response via /bridge/import returns sr_gismo follow-ups + sr_token
    imp = client.post(f"/bridge/import?job={j2['id']}&k={k}", data=json.dumps(league_payload), headers=sb, content_type="text/plain").get_json()
    assert imp["ok"] is True
    assert imp["sr_token"] == tok
    # fixtures first: a league answer does not queue stats; those come for the games the person ticks
    assert not any("/stats_match_stats/" in item["url"] for item in imp["add"])

