"""Choosing games after the price check, and the strong pick rules on Value Singles."""
import json
import time

import pytest

from app import chosen, store
from app.analysis import price, today
from app.db import connect
from app.routes import bridge
from app.sources.sportybet import importer
from conftest import future
from test_calendar import DAY, HERE, SB, TOK, calendar, dear, fetch, info, listed
from test_first_real_run import _seed_sportradar_stats

EID, MID = "sr:match:72221292", "72221292"
pytestmark = pytest.mark.strong


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def game(ev, mid):
    return {**ev, "eventId": f"sr:match:{mid}"}


def page(client, q="?sport=fb"):
    return client.get("/quick" + q).get_data(as_text=True)


def cards(html):
    return html.count('<article class="pick')


def put(con, ev, on=True, nostats=True):
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": ev}))
    chosen.set_fair(con, ev["eventId"], price.cheapest(ev))
    if on is not None:
        chosen.mark(con, ev["eventId"], on, nostats)


def first_trip(client, con, ev, passed=True):
    """The click up to the point where the button waits: markets of games 1 to 3, and whether each has stats."""
    calendar(con, listed(ev, 1), listed(ev, 2), listed(ev, 3))
    k = bridge.key(con)
    r = fetch(client, ["sr:tournament:17"], ev["estimateStartTime"], ask=True).get_json()
    j = client.get(f"/bridge/job?v=9&k={k}" + (f"&srt={TOK}" if passed else ""), headers=SB).get_json()
    assert j["choose"] and len(j["requests"]) == 3
    send = lambda obj: client.post(f"/bridge/import?job={r['id']}&k={k}", data=json.dumps(obj), headers=SB).get_json()["add"]
    asked = [q["url"] for e in (game(ev, 1), game(dear(ev), 2), game(ev, 3)) for q in send({"bizCode": 10000, "data": e})]
    if passed:
        assert send(info(1, 42, 34, leaguetable=True, headtohead=True)) == []                  # no stats before the games are chosen
        send(info(3, 42, 34, leaguetable=False, headtohead=False))
    return r["id"], k, asked


def test_the_button_waits_and_the_same_click_brings_the_stats(client, con, arsenal):
    ev = future(arsenal, 30)
    job, k, asked = first_trip(client, con, ev)
    assert [u.split("/gismo/")[1] for u in asked] == ["match_info/1", "match_info/3"]          # nothing for the game that costs too much
    assert client.get(f"/bridge/wait?job={job}&k={k}", headers=SB).get_json() == {"again": True}
    s = client.get(f"/bridge/status?job={job}").get_json()
    assert s["status"] == "choose" and s["live"] and "step=choose" in s["choose_url"] and "2 have a fair price, 1 costs too much" in s["summary"]
    html = page(client, "?sport=fb&step=choose")
    assert html.count('name="eid"') == 2 and "stats: Available" in html.replace('<span class="good">', "") and "stats: None" in html.replace("<span>", "").replace('<span class="">', "")
    ticks = {g["eid"]: g["tick"] for g in chosen.listing(con, "sr:sport:1", int(time.time() * 1000))}
    assert ticks == {"sr:match:1": True, "sr:match:3": False}                                  # no stats, so not ticked for you
    r = client.post("/bridge/choose-games", data={"sport": "fb", "eid": ["sr:match:1", "sr:match:2"]}, headers=HERE).get_json()
    assert r["live"] and r["id"] == job                                                        # no second click
    go = client.get(f"/bridge/wait?job={job}&k={k}", headers=SB).get_json()["requests"]
    assert any(q["url"].endswith("stats_team_lastx/42") for q in go) and not any(q["url"].endswith("/3") for q in go)
    assert chosen.all_marks(con)["1"]["no"] is False and chosen.all_marks(con)["3"]["no"] is True and "2" not in chosen.all_marks(con)
    client.post(f"/bridge/done?job={job}&k={k}&failed=0", headers=SB)
    s = client.get(f"/bridge/status?job={job}").get_json()
    assert s["status"] == "done" and "1 chosen" in s["summary"] and s["skipped"]                # the stats were asked for and none came: said, not hidden


def test_a_closed_tab_needs_one_more_click_and_says_so(client, con, arsenal):
    job, k, _ = first_trip(client, con, future(arsenal, 30))
    client.get(f"/bridge/wait?job={job}&k={k}", headers=SB)
    bridge._save(con, {**bridge._job(con), "heard": int(time.time()) - 100})
    assert not client.get("/bridge/status").get_json()["live"]
    r = client.post("/bridge/choose-games", data={"sport": "fb", "eid": ["sr:match:1"]}, headers=HERE).get_json()
    assert r["id"] != job and not r.get("live") and r["n"] > 3
    assert client.get(f"/bridge/wait?job={job}&k={k}", headers=SB).get_json() == {"stop": True}  # the old tab lets go
    assert client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()["id"] == r["id"]


def test_a_choice_handed_to_a_dead_tab_is_not_lost(client, con, arsenal):
    job, k, _ = first_trip(client, con, future(arsenal, 30))
    client.get(f"/bridge/wait?job={job}&k={k}", headers=SB)
    client.post("/bridge/choose-games", data={"sport": "fb", "eid": ["sr:match:1"]}, headers=HERE)
    n = len(client.get(f"/bridge/wait?job={job}&k={k}", headers=SB).get_json()["requests"])     # taken by a tab that closes now
    assert not client.get(f"/bridge/status?job={job}").get_json()["lost"]
    bridge._save(con, {**bridge._job(con), "given_at": int(time.time()) - 100})
    assert client.get(f"/bridge/status?job={job}").get_json()["lost"]
    assert client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()["choose"]
    assert len(client.get(f"/bridge/wait?job={job}&k={k}", headers=SB).get_json()["requests"]) == n
    assert not client.get(f"/bridge/status?job={job}").get_json()["lost"]


def test_an_older_button_that_does_not_wait_still_leads_to_the_choice(client, con, arsenal):
    job, k, _ = first_trip(client, con, future(arsenal, 30), passed=False)
    said = client.post(f"/bridge/done?job={job}&k={k}&failed=0", headers=SB).get_json()["summary"]
    s = client.get(f"/bridge/status?job={job}").get_json()
    assert "Now choose your games" in said and s["status"] == "choose" and not s["live"]
    assert "Not checked" in page(client, "?sport=fb&step=choose")                               # no pass yet, so nobody knows if there are stats
    j = client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()
    assert j["id"] == job and j["choose"] and j["requests"] == []                              # clicked again before choosing: it waits


def test_choosing_checks_what_it_is_given(client, con, arsenal):
    err = lambda **d: client.post("/bridge/choose-games", data={"sport": "fb", **d}, headers=HERE).get_json()["error"]
    assert "Fetch the leagues again" in err(eid="sr:match:9")
    put(con, future(arsenal, 30), on=None)
    assert "Tick at least one" in err() and "Tick at least one" in err(eid="sr:match:9")
    assert client.post("/bridge/choose-games", data={"eid": EID}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_only_chosen_and_complete_games_give_picks(client, con, arsenal):
    ev = future(arsenal, 30)
    put(con, ev, on=None)
    assert cards(page(client, "?sport=fb&step=3")) == 0
    chosen.mark(con, EID, False)
    assert cards(page(client, "?sport=fb&step=3")) == 0
    chosen.mark(con, EID, True, nostats=True)
    html = page(client, "?sport=fb&step=3")
    assert cards(html) == 1 and "1 game checked, 1 strong pick." in html
    con.execute("UPDATE events SET full_at=NULL")
    con.commit()
    assert cards(page(client, "?sport=fb&step=3")) == 0                                         # only the short list: no pick


def test_a_game_chosen_for_its_stats_waits_until_they_are_in(client, con, arsenal):
    put(con, future(arsenal, 30), nostats=False)
    html = page(client, "?sport=fb&step=3")
    assert cards(html) == 0 and "still waits for stats" in html
    _seed_sportradar_stats(con)
    assert "still waits for stats" not in page(client, "?sport=fb&step=3")


def test_the_limit_is_3_and_5_when_you_choose_the_market(con, arsenal):
    put(con, future(arsenal, 30))
    now = int(time.time() * 1000)
    costs = lambda m: [c["cost"] for _, cs in today.games_with_candidates(con, "fb", now, now + 5 * DAY, families=["goals", "corners"], max_cost=m) for c in cs]
    three, five = costs(3.0), costs(5.0)
    assert three and max(three) <= 3 and max(five) > 3 and max(five) <= 5 and len(five) > len(three)
    assert price.limit({"fam": ""}) == 3 and price.limit({"fam": "corners"}) == 5 and price.limit(None) == 3


def test_stats_that_point_against_a_pick_take_it_out(con, arsenal, monkeypatch):
    from app.analysis import reasoning
    put(con, future(arsenal, 30))
    now, real = int(time.time() * 1000), reasoning.reason_match

    def shifted(by):
        def run(priced, **k):
            out = real(priced, **k)
            for label, r in out["by_label"].items():
                r.update(basis="prices and stats", reasoned_ev=priced[label]["ret"] - 1 - by, verdict="PASS")
            return out
        monkeypatch.setattr(reasoning, "reason_match", run)
        g, cs = today.games_with_candidates(con, "fb", now, now + 5 * DAY, families=["goals"])[0]
        return len(cs), g["against"]
    assert shifted(0.01)[0] > 0 and shifted(0.01)[1] == 0
    assert shifted(0.05)[0] == 0 and shifted(0.05)[1] > 0


def test_basketball_goes_by_the_same_rules(client, con):
    from test_calendar import nba
    put(con, nba(), nostats=True)
    now = int(time.time() * 1000)
    games = today.games_with_candidates(con, "bb", now, now + 5 * DAY, families=["lines", "totals", "halves", "quarters"])
    assert games[0][1] and all(c["cost"] <= 3 for c in games[0][1])
    html = page(client, "?sport=bb&step=choose")
    assert "Memphis" in html and 'name="eid"' in html


def test_a_waiting_choice_opens_first_and_is_remembered(client, con, arsenal):
    put(con, future(arsenal, 30), on=None)
    is_open = lambda h: 'id="choose" open' in h
    assert is_open(page(client)) and not is_open(page(client, "?sport=fb&step=3"))
    chosen.mark(con, EID, False)
    assert not is_open(page(client))
    assert chosen.listing(con, "sr:sport:1", int(time.time() * 1000))[0]["tick"] is False
