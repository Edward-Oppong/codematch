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
    todo = list(client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()["requests"])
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
    assert len(re.findall('class="lg-chip"', html)) == 1 and "256 upcoming games in 1 league" in html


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


def dmy(ms):
    return time.strftime("%d/%m/%Y", time.gmtime(ms / 1000))


def fetch(client, tids, start, end=None, sport="fb", ask=False):
    return client.post("/bridge/fetch-leagues", data={**({} if ask else {"all": "1"}), "sport": sport, "from": dmy(start), "to": dmy(end or start), "tid": tids}, headers=HERE)


def info(mid, home, away, **cover):
    """The real shape of match_info: both teams, the season and what Sportradar holds for the league."""
    return {"queryUrl": f"match_info/{mid}", "doc": [{"event": "match_info", "data": {"match": {
        "_id": mid, "_sid": 1, "_seasonid": 7, "_utid": 17, "statscoverage": cover,
        "teams": {"home": {"_id": 4872, "uid": home, "name": "Arsenal", "mediumname": "Arsenal FC"},
                  "away": {"_id": 4870, "uid": away, "name": "Leeds", "mediumname": "Leeds United"}}}}}]}


def dear(ev):
    """The same game with every price cut, so nothing in it is worth a look."""
    ev = copy.deepcopy(ev)
    for m in ev["markets"]:
        for o in m["outcomes"]:
            o["odds"] = str(round(max(1.01, float(o["odds"]) * 0.7), 2))
    return ev


def listed(ev, mid, total=1300, league="sr:tournament:17"):
    return {"eventId": f"sr:match:{mid}", "estimateStartTime": ev["estimateStartTime"], "homeTeamName": "Arsenal", "awayTeamName": "Leeds United",
            "totalMarketSize": total, "markets": [], "sport": {"id": "sr:sport:1", "category": {"name": "England", "tournament": {"id": league, "name": "PL"}}}}


def calendar(con, *events, league="sr:tournament:17"):
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": {"totalNum": len(events), "tournaments": [
        {"id": league, "name": "PL", "categoryName": "England", "events": list(events)}]}}))


def test_ticked_leagues_bring_markets_then_stats_only_for_fair_games(client, con, arsenal):
    ev = future(arsenal, 30)
    calendar(con, listed(ev, 1), listed(ev, 2))
    client.get(f"/bridge/job?v=9&k={bridge.key(con)}&srt={TOK}&srb=https://widgets.fn.sportradar.com/common/en/Etc:UTC/gismo", headers=SB)
    r = fetch(client, ["sr:tournament:17"], ev["estimateStartTime"]).get_json()
    assert r["n"] == 2 and not r["need_pass"] and r["url"] is None
    games = {"1": {**ev, "eventId": "sr:match:1"}, "2": {**dear(ev), "eventId": "sr:match:2"}}

    def answer(u):
        if "factsCenter/event?" in u:
            return {"bizCode": 10000, "data": games[u[-1]]}
        return info(1, 42, 34) if u.endswith("/match_info/1") else None
    asked, s = click(client, con, r["id"], answer)
    assert "/match_info/1" in " ".join(asked) and "/match_info/2" not in " ".join(asked)          # no stats for a game with no fair price
    for tail in ("stats_team_lastx/42", "stats_team_lastx/34", "stats_team_versusrecent/42/34", "stats_season_tables/7", "stats_season_uniqueteamstats/7"):
        assert any(u.endswith("/" + tail) for u in asked), tail
    assert "2 games in with every market. 1 has a fair price, 1 costs too much and was set aside" in s["summary"]
    assert not s["skipped"] and "step=3" in s["redirect_to"] and "date=" in s["redirect_to"]
    html = client.get(s["redirect_to"]).get_data(as_text=True)
    assert "checked, every price costs too much" in html and dmy(ev["estimateStartTime"]) in html


def test_what_sportradar_does_not_cover_is_not_asked_for(client, con, arsenal):
    ev = {**future(arsenal, 30), "eventId": "sr:match:1"}
    calendar(con, listed(ev, 1))
    client.get(f"/bridge/job?v=9&k={bridge.key(con)}&srt={TOK}", headers=SB)
    r = fetch(client, ["sr:tournament:17"], ev["estimateStartTime"]).get_json()
    no = info(1, 42, 34, headtohead=False, lineups=False, disciplinary=False, leaguetable=True, overunder=False, topgoals=False)
    asked, _ = click(client, con, r["id"], lambda u: {"bizCode": 10000, "data": ev} if "factsCenter" in u else no if "match_info" in u else None)
    text = " ".join(asked)
    assert "stats_season_tables/7" in text and "stats_team_lastx/42" in text
    assert not any(x in text for x in ("versusrecent", "usuallineup", "teamdisciplinary", "overunder", "topgoals"))


def test_the_pass_is_kept_with_its_address_until_it_runs_out(client, con):
    k, base = bridge.key(con), "https://widgets.fn.sportradar.com/common/en/Etc:UTC/gismo"
    long = f"exp={int(time.time()) + 90000}~hmac=abc"
    client.get("/bridge/job", query_string={"v": "9", "k": k, "srt": long, "srb": base}, headers=SB)
    got = client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()
    assert got["sr_token"] == long and got["sr_base"] == base and bridge.stats_pass_until(con) - time.time() > 86400
    client.get("/bridge/job", query_string={"v": "9", "k": k, "srt": long, "srb": "https://evil.example/gismo"}, headers=SB)
    assert client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()["sr_base"] == base           # only Sportradar's own addresses
    client.post(f"/bridge/import?badpass=1&k={k}", data="", headers=SB)
    assert client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()["sr_token"] == ""


def test_without_a_pass_a_match_page_opens_and_the_markets_still_come(client, con, arsenal):
    ev = {**future(arsenal, 30), "eventId": "sr:match:1"}
    calendar(con, listed(ev, 1, 1300), {**listed(ev, 2, 4), "homeTeamName": "Tiny"})
    r = fetch(client, ["sr:tournament:17"], ev["estimateStartTime"]).get_json()
    assert r["need_pass"] and r["url"].endswith("/Arsenal_vs_Leeds_United/sr:match:1")               # the biggest game, not the first
    j = client.get(f"/bridge/job?v=9&k={bridge.key(con)}", headers=SB).get_json()
    assert j["want_stats"] and len(j["requests"]) == 2
    bridge._save(con, {**bridge._job(con), "status": "waiting"})
    _, s = click(client, con, r["id"], lambda u: {"bizCode": 10000, "data": ev} if u.endswith("A1") else None)
    assert s["skipped"] and "Team stats were NOT fetched" in s["summary"] and s["picks_url"].startswith("/quick?")


def test_a_basketball_league_goes_the_same_way(client, con):
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "nba_clippers_memphis.jsonl"), encoding="utf-8") as f:
        ev = json.loads(f.readline())["data"]
    ev["estimateStartTime"] = int(time.time() * 1000) + DAY
    mid = ev["eventId"].split(":")[-1]
    e = {**listed(ev, mid, 341, "sr:tournament:132"), "homeTeamName": ev["homeTeamName"], "awayTeamName": ev["awayTeamName"]}
    e["sport"] = {"id": "sr:sport:2", "category": {"name": "USA"}}
    calendar(con, e, league="sr:tournament:132")
    assert fetch(client, ["sr:tournament:132"], ev["estimateStartTime"]).status_code == 400          # not a football league
    r = fetch(client, ["sr:tournament:132"], ev["estimateStartTime"], sport="bb").get_json()
    asked, s = click(client, con, r["id"], lambda u: {"bizCode": 10000, "data": ev} if "factsCenter" in u else None)
    assert asked[-1].endswith(f"/match_info/{mid}") and "1 has a fair price" in s["summary"]
    assert con.execute("SELECT full_at FROM events").fetchone()["full_at"]                            # 319 of the 341 listed is the whole game


def nba():
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "nba_clippers_memphis.jsonl"), encoding="utf-8") as f:
        ev = json.loads(f.readline())["data"]
    return {**ev, "estimateStartTime": int(time.time() * 1000) + DAY}


def test_a_fetch_from_the_basketball_leagues_page_brings_markets_and_stats_too(client, con):
    """It used to stop at the league list: 63 games were called ready, and not one had stats."""
    ev = nba()
    mid, far = ev["eventId"].split(":")[-1], {**ev, "eventId": "sr:match:5", "estimateStartTime": ev["estimateStartTime"] + 20 * DAY}
    league = {"bizCode": 10000, "data": [{"id": "sr:tournament:132", "name": "NBA", "categoryName": "USA", "sportId": "sr:sport:2", "events": [ev, far]}]}
    importer.import_text(con, json.dumps(league))
    html = client.get("/quick?sport=bb&step=2").get_data(as_text=True)
    assert "game ready" not in html and "short list of markets only" in html                         # a list with 100 rows is still only the list
    store.save_settings(con, pick_all=True)
    r = client.post("/basketball/queue", data={"tid": "sr:tournament:132", "other_opt": "1"}, headers=HERE).get_json()
    assert r["need_pass"] and "/basketball/" in r["url"] and r["url"].endswith(ev["eventId"])
    asked, s = click(client, con, r["id"], lambda u: {"bizCode": 10000, "data": ev} if "factsCenter/event?" in u else league if "pcEvents" in u else None)
    assert asked[-1].endswith(f"/match_info/{mid}") and not any("A5" in u or u.endswith("/5") for u in asked)      # not the game three weeks away
    assert "1 game in with every market. 1 has a fair price" in s["summary"] and s["skipped"]
    assert "1 game ready" in client.get("/quick?sport=bb&step=2").get_data(as_text=True)


def test_an_old_bookmark_is_named_as_the_reason(client, con):
    ev = nba()
    e = {**listed(ev, ev["eventId"].split(":")[-1], 341, "sr:tournament:132"), "sport": {"id": "sr:sport:2", "category": {"name": "USA"}}}
    calendar(con, e, league="sr:tournament:132")
    r = fetch(client, ["sr:tournament:132"], ev["estimateStartTime"], sport="bb").get_json()
    k = bridge.key(con)
    client.get(f"/bridge/job?v=7&k={k}", headers=SB)
    client.post(f"/bridge/import?job={r['id']}&k={k}", data=json.dumps({"bizCode": 10000, "data": ev}), headers=SB)
    client.post(f"/bridge/done?job={r['id']}&failed=0&k={k}", headers=SB)
    s = client.get(f"/bridge/status?job={r['id']}").get_json()
    assert s["skipped"] and s["old_button"] and "is an old one" in s["summary"]
    assert "bookmark is an old one" in client.get("/quick?sport=bb").get_data(as_text=True)


def test_dates_leagues_and_empty_days_are_checked(client, con):
    now = int(time.time() * 1000)
    calendar(con, listed({"estimateStartTime": now + 20 * DAY}, 1), listed({"estimateStartTime": now + 5 * DAY}, 2))
    store.save_settings(con, picks_filters={"fb": {"tid": ["sr:tournament:1"], "lo": 1.5}})
    bad = lambda **d: client.post("/bridge/fetch-leagues", data={"from": "27/12/2026", "to": "28/12/2026", "tid": ["x"], **d}, headers=HERE).get_json()["error"]
    assert "like 27/12/2026" in bad(**{"from": "27-12"}) and "after the last" in bad(to="01/01/2026") and "Tick at least" in bad(tid=[])
    assert "no games left" in fetch(client, ["sr:tournament:17"], now + 9 * DAY).get_json()["error"]
    assert fetch(client, ["sr:tournament:17"], now, now + 6 * DAY).get_json()["n"] == 1
    assert fetch(client, ["sr:tournament:17"], now, now + 30 * DAY).get_json()["n"] == 2
    assert store.settings(con)["picks_filters"]["fb"] == {"tid": [], "lo": 1.5}
    assert "date=" in bridge._job(con)["redirect_to"] and ".." in bridge._job(con)["redirect_to"]


def test_more_than_two_hundred_games_go_in_turns(client, con):
    now = int(time.time() * 1000)
    calendar(con, *[listed({"estimateStartTime": now + DAY + i * 1000}, i) for i in range(1, 231)])
    r = fetch(client, ["sr:tournament:17"], now, now + 2 * DAY).get_json()
    assert r["n"] == 200 and "for the other 30" in r["notes"][0]


def test_a_game_that_came_in_part_is_not_called_full(con, arsenal):
    ev = {**future(arsenal, 30), "eventId": "sr:match:1"}
    calendar(con, listed(ev, 1, 1347))
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": {**ev, "markets": ev["markets"][:300]}}))
    assert con.execute("SELECT full_at FROM events").fetchone()["full_at"] is None
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": ev}))
    assert con.execute("SELECT full_at FROM events").fetchone()["full_at"]


def test_many_games_saved_at_once_all_get_in(app, arsenal):
    """A refresh brings four games at a time, all saved before. Unchanged prices used to end in 'database is locked'."""
    import threading
    path, bad = app.config["DB_PATH"], []

    def save(i):
        c = connect(path)
        try:
            for _ in range(3):
                store.save_event(c, {**arsenal, "eventId": f"sr:match:{i}"}, full=True)
        except Exception as e:
            bad.append(repr(e))
    for _ in range(2):
        t = [threading.Thread(target=save, args=(i,)) for i in range(4)]
        [x.start() for x in t]
        [x.join() for x in t]
    assert bad == []


def test_dates_are_read_and_written_the_way_people_type_them():
    from app import dates
    assert dates.show("2026-12-27..2026-12-31") == "27/12/2026 to 31/12/2026" and dates.show("27/12/2026") == "27/12/2026"
    assert dates.span("31/02/2026") is None and dates.span("31/12/2026 to 27/12/2026") is None and dates.span("x") is None
    a, b = dates.window(*dates.span("27/12/2026 to 28/12/2026"))
    assert b - a == 2 * DAY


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
