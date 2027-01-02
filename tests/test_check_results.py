"""Check results (Eddie, 30 Dec 2026): paste a booking code or a match number and see which picks won."""
import json

import pytest

from app import store
from app.analysis import check
from app.db import connect
from app.routes import bridge
from conftest import future
from test_calendar import HERE
from test_fixtures_across_codes import multi_code
from test_results import finished
from test_workflow import Button

pytestmark = pytest.mark.strong


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def _games(arsenal, *hours):
    out = []
    for i, h in enumerate(hours):
        g = future(arsenal, hours=h)
        g.update(eventId=f"sr:match:{7000001 + i}", homeTeamName=f"Home{i}", awayTeamName=f"Away{i}")
        out.append(g)
    return out


def _ask(client, **f):
    return client.post("/slips/check", data=f, headers=HERE)


def _text(client, url="/slips/results"):
    return " ".join(client.get(url).get_data(as_text=True).split())


def test_what_he_pastes_is_understood():
    codes, matches, bad = check.read("40jgeb, 72221518\nhttps://www.sportybet.com/gh/sport/football/england/premier_league/a_vs_b/sr%3Amatch%3A999 sr:match:72221518 ??")
    assert codes == ["40JGEB"] and matches == ["sr:match:72221518", "sr:match:999"] and bad == ["??"]


def test_a_code_is_fetched_then_its_scores_and_each_pick_is_told(client, con, arsenal):
    a, b, c, d = _games(arsenal, -6, -5, -5, 20)
    r = _ask(client, what="abc123").get_json()
    btn = Button(client, con)
    assert [q["url"][-6:] for q in btn.click()["requests"]] == ["ABC123"]
    btn.send(r["id"], multi_code("ABC123", [(a, "1", "", "Home"), (b, "18", "total=2.5", "Over 2.5"), (c, "166", "total=9.5", "Over 9.5"), (d, "1", "", "Home")]))
    add = btn.done(r["id"])["add"]
    assert len(add) == 3 and not any("7000004" in q["url"] for q in add)                  # the game still to come is not asked for
    btn.send(r["id"], finished(a, (1, 0), (1, 1)))
    btn.send(r["id"], finished(b, (0, 0), (1, 0)))
    btn.send(r["id"], finished(c, (0, 0), (0, 0)))
    assert btn.done(r["id"])["summary"] == "3 scores in." and btn.status(r["id"])["redirect_to"] == "/slips/results"
    got = check.code(con, "ABC123", __import__("time").time() * 1000)
    assert {x["match"]: x["status"] for x in got["rows"]} == {"Home0 v Away0": "won", "Home1 v Away1": "lost", "Home2 v Away2": "manual", "Home3 v Away3": "coming"}
    assert got["status"] == "lost" and got["back"] == 0 and got["rows"][0]["status"] == "lost"          # what lost it comes first
    html = _text(client)
    assert "1 of 4" in html and "1 pick lost it." in html and "2:1" in html and "You say" in html
    assert not store.get_blob(con, "review_job") and _ask(client, what="ABC123").get_json() == {"go": "/slips/results"}      # all known now: no fetch


def test_a_won_code_says_what_came_back_and_a_refund_counts_as_one(client, con, arsenal):
    a, b = _games(arsenal, -6, -5)
    code = multi_code("WON777", [(a, "1", "", "Home"), (b, "18", "total=3", "Over 3")])
    odds = float(next(o["odds"] for m in a["markets"] if m["id"] == "1" for o in m["outcomes"] if o["desc"] == "Home"))
    btn = Button(client, con)
    r = _ask(client, what="WON777").get_json(); btn.click()
    btn.send(r["id"], code); btn.done(r["id"])
    btn.send(r["id"], finished(a, (1, 0), (0, 0))); btn.send(r["id"], finished(b, (2, 0), (1, 0))); btn.done(r["id"])
    got = check.code(con, "WON777", 9e15)
    assert got["status"] == "won" and got["n"]["void"] == 1 and got["back"] == pytest.approx(100 * odds)
    assert "gave the stake back" in _text(client)


def test_a_code_sportybet_no_longer_opens_is_said_plainly(client, con):
    r = _ask(client, what="GONE99").get_json()
    btn = Button(client, con); btn.click()
    btn.send(r["id"], {"bizCode": 19000, "message": "expired", "data": None})
    btn.done(r["id"])
    assert btn.status(r["id"])["redirect_to"] == "/slips/results"
    html = _text(client)
    assert "GONE99: picks not known." in html and "100 gave back" not in html


def test_a_code_made_here_is_checked_without_asking_for_the_code(client, con, arsenal):
    a, = _games(arsenal, -6)
    store.save_event(con, a, full=True)
    oid = next(o["id"] for m in a["markets"] if m["id"] == "1" for o in m["outcomes"] if o["desc"] == "Home")
    store.put_blob(con, "made_code:MINE01", "meta", {"picks": [{"sel": {"eventId": a["eventId"], "marketId": "1", "specifier": "", "outcomeId": oid},
                                                              "match": "Home0 v Away0", "label": "1X2: Home", "odds": 1.5, "prob": .6}], "ts": 1})
    assert "Check the 1 code I made" in _text(client)
    r = _ask(client, how="made").get_json()
    btn = Button(client, con)
    assert [q["url"].split("eventId=")[1] for q in btn.click()["requests"]] == ["sr%3Amatch%3A7000001"]
    btn.send(r["id"], finished(a, (0, 0), (1, 0))); btn.done(r["id"])
    assert check.code(con, "MINE01", 9e15)["back"] == pytest.approx(150)


def test_a_match_number_shows_its_score_and_name(client, con, arsenal):
    a, = _games(arsenal, -6)
    r = _ask(client, what="7000001").get_json()
    btn = Button(client, con); btn.click()
    btn.send(r["id"], finished(a, (1, 1), (2, 0))); btn.done(r["id"])
    html = _text(client)
    assert "Home0 v Away0 3:1" in html and "Half time 1:1" in html and "showed you no pick" in html


def test_scores_that_come_with_the_code_are_used(client, con, arsenal):
    a, = _games(arsenal, -6)
    code = multi_code("ENDED1", [(a, "1", "", "Home")])
    code["data"]["outcomes"][0].update(matchStatus="Ended", gameScore=["0:0", "0:1"], setScore="0:1")
    r = _ask(client, what="ENDED1").get_json()
    btn = Button(client, con); btn.click(); btn.send(r["id"], code)
    assert not btn.done(r["id"]).get("add") and check.code(con, "ENDED1", 9e15)["status"] == "lost"


def test_he_can_mark_a_pick_and_wrong_text_is_said(client, con, arsenal):
    a, = _games(arsenal, -6)
    btn = Button(client, con)
    r = _ask(client, what="MARK11").get_json(); btn.click()
    btn.send(r["id"], multi_code("MARK11", [(a, "166", "total=9.5", "Over 9.5")])); btn.done(r["id"])
    btn.send(r["id"], finished(a, (0, 0), (0, 0))); btn.done(r["id"])
    key = store.load_legs(con, "MARK11")[0]["sel_key"]
    client.post("/results/leg", data={"code": "MARK11", "sel_key": key, "status": "won", "back": "/slips/results"}, headers=HERE)
    assert check.code(con, "MARK11", 9e15)["status"] == "won" and "Undo" in _text(client)
    assert _ask(client, what="??").status_code == 400 and "not a booking code" in _ask(client, what="??").get_json()["error"] and _ask(client, what="").status_code == 400
    assert "Check results" in _text(client, "/slips")


def test_a_game_without_a_score_can_be_marked(client, con, arsenal):
    a, b = _games(arsenal, -6, -6)
    btn = Button(client, con)
    for code, legs in (("NOSC11", [(a, "1", "", "Home"), (b, "1", "", "Home")]), ("NOSC22", [(a, "1", "", "Home")])):
        r = _ask(client, what=code).get_json(); btn.click()
        btn.send(r["id"], multi_code(code, legs)); btn.done(r["id"])
    now = __import__("time").time() * 1000
    assert [x["status"] for x in check.code(con, "NOSC11", now)["rows"]] == ["pending", "pending"]
    html = _text(client, "/slips/results?code=NOSC11")
    assert html.count('value="won">Won') >= 2 and "Stake back" in html and "No score yet: get the scores first" in html
    keys = {l["match"]: l["sel_key"] for l in store.load_legs(con, "NOSC11")}
    say = lambda m, s, code="NOSC11": client.post("/results/leg", data={"code": code, "sel_key": keys[m], "status": s, "back": "/slips/results#NOSC11"}, headers=HERE)
    assert say("Home0 v Away0", "won").headers["Location"] == "/slips/results#NOSC11"
    assert check.code(con, "NOSC22", now)["status"] == "won"                                   # the same pick in another code is said once
    say("Home1 v Away1", "void")
    got = check.code(con, "NOSC11", now)
    assert got["status"] == "won" and got["n"]["void"] == 1 and check.need(con, ["NOSC11"], [], now) == []
    say("Home0 v Away0", "lost")
    assert check.code(con, "NOSC11", now)["status"] == "lost"
    say("Home0 v Away0", "")
    assert check.code(con, "NOSC11", now)["status"] == "open" and check.code(con, "NOSC22", now)["status"] == "open"
