"""The calendar: SportyBet's real answer for 27 Dec 2026 (99 games, 39 leagues), then days, leagues, games and one fetch for the ticked."""
import copy
import json
import os
import re
import time

import pytest

from app import fixtures, store
from app.db import connect
from app.routes import bridge
from app.sources.sportybet import importer
from app.sources.sportybet.parse import classify
from conftest import future

SB, HERE = {"Origin": "https://www.sportybet.com"}, {"Origin": "http://localhost"}
TOK = f"exp={int(time.time()) + 3600}~hmac=abc"
DAY = 86400000


@pytest.fixture(scope="module")
def real():
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "calendar_today.json"), encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def moved(cal, days=1):
    """The same games on a coming day, so they have not kicked off."""
    cal = copy.deepcopy(cal)
    start = (int(time.time() * 1000) // DAY + days) * DAY
    for t in cal["data"]["tournaments"]:
        for e in t["events"]:
            e["estimateStartTime"] = start + e["estimateStartTime"] % DAY
    return cal


def page(games, total):
    ev = lambda i, start: {"eventId": f"sr:match:{i}", "estimateStartTime": start, "homeTeamName": f"H{i}", "awayTeamName": f"A{i}", "totalMarketSize": 50,
                           "sport": {"id": "sr:sport:1", "category": {"name": "X", "tournament": {"id": "sr:tournament:9", "name": "L"}}}, "markets": []}
    return {"bizCode": 10000, "data": {"totalNum": total, "tournaments": [{"id": "sr:tournament:9", "name": "L", "categoryName": "X",
                                                                           "events": [ev(i, s) for i, s in games]}]}}


def click(client, con, job, answer):
    """Press CodeMatch on SportyBet: every request of the job is answered, those it brings too."""
    k = bridge.key(con)
    todo = list(client.get(f"/bridge/job?v=7&k={k}", headers=SB).get_json()["requests"])
    asked = []
    while todo:
        q = todo.pop(0)
        asked.append(q["url"])
        body = answer(q["url"])
        if body is not None:
            todo += client.post(f"/bridge/import?job={job}&k={k}", data=json.dumps(body), headers=SB).get_json()["add"]
    client.post(f"/bridge/done?job={job}&failed=0&k={k}", headers=SB)
    return asked, client.get(f"/bridge/status?job={job}").get_json()


def test_the_real_answer_is_read_in_full_and_makes_no_picks(con, real):
    assert classify(real) == "calendar"
    importer.import_text(con, json.dumps(moved(real)))
    b = fixtures.board(con, "sr:sport:1", int(time.time() * 1000))
    assert (b["n"], b["hidden"], b["leagues"]) == (96, 3, 38)               # 99 listed, 3 of them simulated
    assert [d["name"] for d in b["days"]] == ["Tomorrow"]
    assert b["days"][0]["leagues"][0]["name"] == "Premier League" and b["days"][0]["leagues"][0]["category"] == "England"
    g = b["days"][0]["leagues"][0]["games"][0]
    assert g["name"] == "Coventry City v Chelsea" and g["n_total"] == 1944 and g["state"] == "listed"
    assert not con.execute("SELECT 1 FROM events").fetchone() and not con.execute("SELECT 1 FROM picks").fetchone()


def test_one_press_brings_every_page(client, con):
    r = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()
    now = int(time.time() * 1000)
    games = [(1000 + i, now + 3600000 * (1 + i % 200)) for i in range(256)]

    def answer(url):
        p = int(re.search(r"pageNum=(\d+)", url).group(1))
        return page(games[(p - 1) * 100:p * 100], 256)
    asked, s = click(client, con, r["id"], answer)
    assert len(asked) == 3 and all("pcUpcomingEvents" in u and "marketId=1&" in u for u in asked)
    assert s["status"] == "done" and "256 games listed." in s["summary"] and s["redirect_to"] == "/quick?sport=fb&step=2"
    html = client.get("/quick?step=2").get_data(as_text=True)
    assert html.count('name="eid"') == 256 and "256 upcoming games in 1 league" in html


def test_a_short_fetch_says_how_many_are_missing_and_deletes_nothing(client, con):
    now = int(time.time() * 1000)
    importer.import_text(con, json.dumps(page([(1, now + DAY)], 1)))
    con.execute("UPDATE fixtures SET seen_at=seen_at-9999")
    con.commit()
    r = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()
    games = [(1000 + i, now + DAY) for i in range(150)]
    _, s = click(client, con, r["id"], lambda u: page(games[:100], 150) if "pageNum=1" in u else None)
    assert "50 of SportyBet's 150 did not arrive" in s["summary"]
    assert "50 of SportyBet&#39;s 150 games did not arrive" in client.get("/quick?step=1").get_data(as_text=True) or \
        "50 of SportyBet's 150 games did not arrive" in client.get("/quick?step=1").get_data(as_text=True)
    assert con.execute("SELECT 1 FROM fixtures WHERE event_id='sr:match:1'").fetchone()
    r = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()
    click(client, con, r["id"], lambda u: page(games[:100], 150) if "pageNum=1" in u else page(games[100:], 150))
    assert not con.execute("SELECT 1 FROM fixtures WHERE event_id='sr:match:1'").fetchone()      # SportyBet no longer lists it


def test_basketball_has_its_own_calendar(client, con):
    r = client.post("/bridge/calendar", data={"sport": "bb"}, headers=HERE).get_json()
    url = bridge._job(con)["requests"][0]["url"]
    assert "sportId=sr%3Asport%3A2" in url and "marketId=219%2C1" in url and bridge._job(con)["id"] == r["id"]


def test_days_games_that_started_and_later_ones(con):
    now = int(time.time() * 1000)
    noon = (now // DAY) * DAY + DAY // 2
    importer.import_text(con, json.dumps(page([(1, now - 60000), (2, noon + DAY), (3, noon + 2 * DAY), (4, noon + 20 * DAY)], 4)))
    b = fixtures.board(con, "sr:sport:1", now)
    assert b["n"] == 3 and [d["name"] for d in b["days"]][0] == "Tomorrow" and b["days"][-1]["name"] == "Later"
    assert not b["days"][-1]["near"]


def test_a_ticked_game_brings_its_markets_and_its_stats_in_one_trip(client, con, real, arsenal):
    cal = moved(real)
    ev = future(arsenal, 30)
    e = cal["data"]["tournaments"][0]["events"][0]
    e.update(eventId=ev["eventId"], homeTeamName="Arsenal", awayTeamName="Leeds United", estimateStartTime=ev["estimateStartTime"])
    importer.import_text(con, json.dumps(cal))
    r = client.post("/bridge/tick-games", data={"eid": [ev["eventId"]]}, headers=HERE).get_json()
    assert r["n"] == 1 and r["need_pass"] and r["url"].endswith("/Arsenal_vs_Leeds_United/" + ev["eventId"])
    urls = [q["url"] for q in bridge._job(con)["requests"]]
    assert "factsCenter/event?" in urls[0] and urls[1].endswith("/stats_match_stats/" + ev["eventId"].split(":")[-1])
    _, s = click(client, con, r["id"], lambda u: {"bizCode": 10000, "data": ev} if "factsCenter/event?" in u else None)
    assert s["skipped"] and "redirect_to" not in s and s["picks_url"].startswith("/quick?")       # no pass: markets came, and it says the stats did not
    row = con.execute("SELECT n_markets, full_at FROM events").fetchone()
    assert row["n_markets"] == len(ev["markets"]) and row["full_at"]
    html = client.get(s["picks_url"]).get_data(as_text=True)
    assert "1 game ready" in html and "markets in, the stats did not come" in html


def test_with_a_pass_it_goes_straight_to_the_picks(client, con, arsenal):
    ev = future(arsenal, 30)
    importer.import_text(con, json.dumps(page([(1, ev["estimateStartTime"])], 1)))
    client.get(f"/bridge/job?v=7&k={bridge.key(con)}&srt={TOK}", headers=SB)
    r = client.post("/bridge/tick-games", data={"eid": ["sr:match:1"]}, headers=HERE).get_json()
    assert not r["need_pass"] and r["url"] is None
    match = {"queryUrl": "stats_match_stats/1", "doc": [{"event": "stats_match_stats", "data": {"match": {"_id": 1, "_sid": 1, "_seasonid": 7, "teams": {
        "home": {"uid": 42, "name": "Arsenal", "mediumname": "Arsenal FC"}, "away": {"uid": 34, "name": "Leeds", "mediumname": "Leeds United"}}}}}]}
    ev["eventId"] = "sr:match:1"
    asked, s = click(client, con, r["id"], lambda u: {"bizCode": 10000, "data": ev} if "factsCenter/event?" in u else match if "stats_match_stats" in u else None)
    assert any(u.endswith("/stats_team_lastx/42") for u in asked)             # the stats follow from the match answer
    assert not s["skipped"] and s["redirect_to"].startswith("/quick?") and "step=3" in s["redirect_to"]


def test_a_game_far_ahead_lands_on_its_own_day_and_old_league_filters_go(client, con):
    now = int(time.time() * 1000)
    importer.import_text(con, json.dumps(page([(1, now + 20 * DAY), (2, now + 5 * DAY)], 2)))
    store.save_settings(con, picks_filters={"fb": {"tid": ["sr:tournament:1"], "lo": 1.5}})
    client.post("/bridge/tick-games", data={"eid": ["sr:match:2"]}, headers=HERE)
    assert "days=7" in bridge._job(con)["redirect_to"]
    assert store.settings(con)["picks_filters"]["fb"] == {"tid": [], "lo": 1.5}
    client.post("/bridge/tick-games", data={"eid": ["sr:match:1"]}, headers=HERE)
    assert "date=" + time.strftime("%Y-%m-%d", time.gmtime(now / 1000 + 20 * 86400)) in bridge._job(con)["redirect_to"]


def test_more_than_thirty_go_in_turns_and_none_or_started_games_are_refused(client, con):
    now = int(time.time() * 1000)
    importer.import_text(con, json.dumps(page([(i, now + DAY + i * 1000) for i in range(1, 46)] + [(99, now - DAY // 2)], 46)))
    r = client.post("/bridge/tick-games", data={"eid": [f"sr:match:{i}" for i in range(45, 0, -1)]}, headers=HERE).get_json()
    assert r["n"] == 30 and "other 15 stay ticked" in r["notes"][0]
    assert "sr%3Amatch%3A1" in bridge._job(con)["requests"][0]["url"]          # the first by kick-off
    assert client.post("/bridge/tick-games", data={}, headers=HERE).status_code == 400
    assert "kicked off" in client.post("/bridge/tick-games", data={"eid": ["sr:match:99"]}, headers=HERE).get_json()["error"]


def test_a_small_game_is_full_when_its_own_page_was_fetched(con, arsenal):
    ev = future(arsenal, 30)
    ev["markets"] = ev["markets"][:20]
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": [{"id": "sr:tournament:17", "name": "PL", "events": [ev]}]}))
    state = lambda: fixtures.board(con, "sr:sport:1", int(time.time() * 1000))["days"][0]["leagues"][0]["games"][0]["state"]
    assert state() == "short"
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": ev}))
    assert state() == "in"
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": [{"id": "sr:tournament:17", "name": "PL", "events": [ev]}]}))
    assert state() == "in"                                                     # a later league fetch does not undo it
