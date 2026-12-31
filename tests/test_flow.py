"""Today is one page with three steps, and each fetch leads to the next one."""
import json
import re
import time

import pytest

from app import store
from app.db import connect
from app.routes import bridge
from conftest import future
from test_reasoning import _seed_sportradar_stats

SB = {"Origin": "https://www.sportybet.com"}
TOK = f"exp={int(time.time()) + 3600}~hmac=abc"
pytestmark = pytest.mark.stats_required


def _con(app):
    return connect(app.config["DB_PATH"])


def _game(con, arsenal, hours, eid="sr:match:72221292", home=None):
    ev = future(arsenal, hours)
    ev["eventId"] = eid
    if home:
        ev["homeTeamName"] = home
    store.save_event(con, ev)
    return eid


def _open(html):
    """Which step is the current one."""
    return [t.strip() for t in re.findall(r'class="card flow now[^"]*"[^>]*>\s*<(?:summary|h3)><span class="n">[^<]*</span>\s*(?:<b>)?([^<]+)', html)]


def _tick(client, *eids):
    return client.post("/bridge/stats-games", data={"eid": list(eids)}, headers={"Origin": "http://localhost"}).get_json()


def test_the_open_step_follows_where_you_are(client, app, arsenal):
    assert _open(client.get("/quick").get_data(as_text=True)) == ["Your leagues"]
    con = _con(app)
    _game(con, arsenal, 30)
    html = client.get("/quick").get_data(as_text=True)
    assert _open(html) == ["Your leagues"] and "Waiting for stats: 1 game" in html
    _seed_sportradar_stats(con)
    html = client.get("/quick?days=3&mode=value").get_data(as_text=True)
    assert _open(html) == ["Your picks"] and "Stats in for 1 of 1" in html
    assert _open(client.get("/quick?step=1").get_data(as_text=True)) == ["Your leagues"]


def test_leagues_are_listed_and_nothing_is_ticked_for_you(client, app, arsenal):
    con = _con(app)
    _game(con, arsenal, 26, "sr:match:1", "Aaa")
    _game(con, arsenal, 27, "sr:match:2", "Bbb")
    store.put_blob(con, "sr_none:2", "meta", {"why": "x", "ts": 1})
    store.put_blob(con, "calendar:sr:sport:1", "meta", {"total": 0, "started": 1})
    con.execute("INSERT INTO fixtures(event_id, sport_id, tournament_id, tournament, category, home, away, start_ms, n_total, simulated, seen_at) SELECT event_id, COALESCE(sport_id, 'sr:sport:1'), tournament_id, tournament, category, home, away, start_ms, 1300, 0, ? FROM events", (int(time.time()),))
    con.commit()
    html = client.get("/quick").get_data(as_text=True)
    ticks = re.findall(r'<input type="checkbox" name="tid" value="sr:[^>]*>', html.split("Your picks")[0])
    assert ticks and not any("checked" in t for t in ticks)
    assert "Sportradar has no stats for this match" in html


def test_a_ticked_match_opens_so_one_click_gives_the_pass_and_the_stats(client, app, arsenal):
    con = _con(app)
    late, soon = _game(con, arsenal, 40, "sr:match:5", "Late"), _game(con, arsenal, 26, "sr:match:6", "Soon")
    r = _tick(client, late, soon)
    assert r["need_pass"] and r["url"].startswith("https://www.sportybet.com/gh/sport/football/") and r["url"].endswith("/sr:match:6")
    j = client.get(f"/bridge/job?v=9&k={bridge.key(con)}&srt={TOK}", headers=SB).get_json()
    assert j["id"] == r["id"] and len(j["requests"]) == 2 and j["sr_token"]
    again = _tick(client, late)
    assert not again["need_pass"] and again["url"] is None              # the pass is still good: any page will do


def test_after_the_stats_you_land_where_your_games_are(client, app, arsenal):
    con = _con(app)
    r = _tick(client, _game(con, arsenal, 50))
    j = bridge._job(con)
    j.update(status="done", sr_received=1)
    bridge._save(con, j)
    assert client.get(f"/bridge/status?job={r['id']}").get_json()["redirect_to"] == "/quick"


def test_a_click_without_the_statistics_tab_can_be_put_right(client, app, arsenal):
    con = _con(app)
    k = bridge.key(con)
    r = _tick(client, _game(con, arsenal, 26))
    client.get(f"/bridge/job?v=9&k={k}", headers=SB)
    client.post(f"/bridge/done?job={r['id']}&failed=0&k={k}", headers=SB)
    s = client.get(f"/bridge/status?job={r['id']}").get_json()
    assert s["skipped"] and "redirect_to" not in s
    j = client.get(f"/bridge/job?v=9&k={k}&srt={TOK}", headers=SB).get_json()      # clicked again, now on Statistics
    assert j["requests"] and j["id"] != r["id"]
    s = client.get(f"/bridge/status?job={r['id']}").get_json()
    assert s["status"] == "fetching"                                              # the page follows it by the first id
    job = bridge._job(_con(app))
    assert job["redirect_to"].startswith("/quick")


def test_a_games_fetch_is_never_held_up_by_missing_stats(client, app):
    con = _con(app)
    bridge._save(con, {"id": "l1", "label": "x", "requests": [], "created": 1, "status": "done", "received": 3, "failed": 0, "msgs": [],
                       "league_import": True, "sr_queued": ["u"]})
    s = client.get("/bridge/status?job=l1").get_json()
    assert not s["skipped"] and s["redirect_to"] == "/quick?step=2"


def test_many_games_are_capped_at_thirty_ticks(client, app, arsenal):
    con = _con(app)
    from app.routes.simple import _flow
    now = int(time.time() * 1000)
    for i in range(45):
        _game(con, arsenal, 0.01, f"sr:match:{1000 + i}", f"T{i}")
    f = _flow(con, "fb", now)
    assert f["n"] >= 45 and sum(1 for g in f["games"] if g.get("tick")) <= 30


def test_basketball_has_the_same_steps(client):
    html = client.get("/quick?sport=bb").get_data(as_text=True)
    assert _open(html) == ["Your leagues"] and "every basketball league" in html


def test_games_without_any_stats_are_named_not_left_hanging(client, app):
    con = _con(app)
    bridge._save(con, {"id": "e1", "label": "x", "requests": [], "created": 1, "status": "done", "received": 0, "failed": 0, "msgs": [],
                       "stats_job": True, "sr_queued": ["u"], "sr_empty": 1})
    s = client.get("/bridge/status?job=e1").get_json()
    assert s["empty"] and not s["skipped"] and "redirect_to" not in s
