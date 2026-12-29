"""The workflow agreed on 29 Dec 2026: set up once, leagues remembered, one bookmark click a session, odds checked before a code is made."""
import datetime
import json
import re
import time

import pytest

from app import store
from app.analysis import llm
from app.db import connect
from app.routes import bridge
from app.sources.sportybet.snippets import BUTTON_VERSION
from conftest import future
from test_calendar import HERE, SB, TOK, calendar, listed
from test_strong_picks import game

pytestmark = pytest.mark.strong
PL = "sr:tournament:17"


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def _days(ms=None):
    a = datetime.datetime.now(datetime.timezone.utc).date()
    z = datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).date() if ms else a
    return {"from": f"{a:%d/%m/%Y}", "to": f"{z:%d/%m/%Y}"}


def _cal(ev, ids):
    return {"bizCode": 10000, "data": {"totalNum": len(ids), "tournaments": [{"id": PL, "name": "Premier League", "categoryName": "England", "events": [listed(ev, i) for i in ids]}]}}


class Button:
    """What the bookmark does, against the app."""
    def __init__(self, client, con, v=BUTTON_VERSION):
        self.c, self.k, self.v = client, bridge.key(con), v

    def click(self):
        return self.c.get(f"/bridge/job?v={self.v}&k={self.k}&srt={TOK}", headers=SB).get_json()

    def wait(self, match=0):
        return self.c.get(f"/bridge/wait?v={self.v}&k={self.k}&m={match}", headers=SB).get_json()

    def take(self, job):
        return self.c.post(f"/bridge/take?job={job}&k={self.k}", headers=SB).get_json()

    def send(self, job, obj):
        return self.c.post(f"/bridge/import?job={job}&k={self.k}", data=json.dumps(obj), headers=SB).get_json()

    def done(self, job):
        return self.c.post(f"/bridge/done?job={job}&k={self.k}&failed=0", headers=SB).get_json()

    def status(self, job):
        return self.c.get(f"/bridge/status?job={job}").get_json()


@pytest.fixture
def button(client, con):
    return Button(client, con)


# ---- set up once ----

def test_a_new_user_is_told_what_to_do_and_an_old_one_is_not(client, con, monkeypatch):
    html = client.get("/quick").get_data(as_text=True)
    assert 'id="setup"' in html and "javascript:" in html and "Groq key" in html
    store.save_settings(con, bridge_used=True)
    html = client.get("/quick").get_data(as_text=True)
    assert 'id="setup"' in html and "The CodeMatch button works." in html
    monkeypatch.setattr(llm, "test_connection", lambda con: (True, "ok"))
    r = client.post("/setup", data={"groq_key": "test-key-1"}, headers=HERE)
    assert r.headers["Location"].endswith("key=ok") and "test-key-1" not in r.get_data(as_text=True)
    html = client.get("/quick").get_data(as_text=True)
    assert 'id="setup"' not in html and "test-key-1" not in html


def test_the_key_can_wait(client, con):
    store.save_settings(con, bridge_used=True)
    client.post("/setup", data={"later": "1", "groq_key": ""}, headers=HERE)
    assert 'id="setup"' not in client.get("/quick").get_data(as_text=True)


def test_the_setup_form_only_answers_this_app(client):
    assert client.post("/setup", data={"groq_key": "x"}, headers={"Origin": "https://evil.example"}).status_code == 403


# ---- leagues are remembered ----

def test_ticked_leagues_are_remembered_and_one_press_does_it_all(client, con, arsenal, button):
    ev = future(arsenal, 30)
    calendar(con, listed(ev, 1))
    r = client.post("/bridge/fetch-leagues", data={"sport": "fb", "tid": [PL], **_days(ev["estimateStartTime"])}, headers=HERE).get_json()
    assert bridge.my_leagues(con, "fb")["tids"] == [PL] and r["id"]
    r = client.post("/bridge/my-leagues", data={"sport": "fb", **_days(ev["estimateStartTime"])}, headers=HERE).get_json()
    j = button.click()
    assert len(j["requests"]) == 1 and "pcUpcomingEvents" in j["requests"][0]["url"] and j["want_stats"]
    button.send(r["id"], _cal(ev, [1, 2]))
    add = button.done(r["id"])["add"]                                        # the second round: the games, one of them new since last time
    assert [re.search(r"(\d+)$", q["url"]).group(1) for q in add] == ["1", "2"]
    assert button.status(r["id"])["status"] == "fetching"
    for i, home in ((1, "Arsenal"), (2, "Chelsea")):
        button.send(r["id"], {"bizCode": 10000, "data": {**game(ev, i), "homeTeamName": home}})
    end = button.done(r["id"])
    s = button.status(r["id"])
    assert "add" not in end and "2 games in" in end["summary"] and s["status"] == "done" and "step=3" in s["redirect_to"] and "date=" in s["redirect_to"]
    html = client.get("/quick").get_data(as_text=True)
    assert "Change leagues" in html and html.count('<article class="pick') == 2


def test_leagues_without_a_game_say_so(client, con, arsenal, button):
    store.save_settings(con, my_leagues={"fb": {"tids": ["sr:tournament:99"], "days": 1}})
    ev = future(arsenal, 30)
    r = client.post("/bridge/my-leagues", data={"sport": "fb", **_days()}, headers=HERE).get_json()
    button.click()
    button.send(r["id"], _cal(ev, [1]))
    assert "add" not in button.done(r["id"])
    s = button.status(r["id"])
    assert s["nothing"] and "no games left" in s["msgs"][-1][1]


def test_a_league_resting_on_these_days_is_not_forgotten(client, con, arsenal):
    ev = future(arsenal, 30)
    calendar(con, listed(ev, 1))
    store.save_settings(con, my_leagues={"fb": {"tids": ["sr:tournament:7"], "days": 3}})
    client.post("/bridge/fetch-leagues", data={"sport": "fb", "tid": [PL], **_days(ev["estimateStartTime"])}, headers=HERE)
    assert bridge.my_leagues(con, "fb")["tids"] == [PL, "sr:tournament:7"]


def test_no_leagues_yet(client):
    assert client.post("/bridge/my-leagues", data={"sport": "fb", **_days()}, headers=HERE).status_code == 400


# ---- one click a session ----

def test_the_waiting_button_is_offered_the_next_fetch_and_takes_it_once(client, con, button):
    assert button.wait() == {"requests": []}
    j = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()["id"]
    assert button.status(j)["listening"] and button.wait() == {"offer": j}
    assert button.status(j)["status"] == "waiting"                           # an offer to a closed tab loses nothing
    assert button.wait() == {"requests": []}                                 # not offered twice at once
    assert len(button.take(j)["requests"]) == 1 and button.status(j)["status"] == "fetching"
    assert button.take(j)["requests"] == [] and button.click()["requests"] == []


def test_a_button_not_heard_from_is_gone(client, con, button):
    j = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()["id"]
    assert not button.status(j)["listening"]
    store.put_blob(con, "button_heard", "meta", {"ts": time.time() - 60, "match": True})
    con.commit()
    assert not button.status(j)["listening"]


def test_stats_need_a_pass_or_a_match_page(client, con, arsenal, button):
    ev = future(arsenal, 30)
    calendar(con, listed(ev, 1))
    button.wait(match=0)
    r = client.post("/bridge/fetch-leagues", data={"sport": "fb", "tid": [PL], **_days(ev["estimateStartTime"])}, headers=HERE).get_json()
    assert not button.status(r["id"])["listening"] and r["need_pass"] and "sr:match:1" in r["url"].replace("%3A", ":")
    store.put_blob(con, "button_heard", "meta", {"ts": time.time(), "match": True})
    con.commit()
    assert button.status(r["id"])["listening"]


def test_waiting_and_taking_need_the_key(client):
    assert client.get("/bridge/wait?k=wrong", headers=SB).status_code == 403 and client.post("/bridge/take?job=x&k=wrong", headers=SB).status_code == 403


# ---- the odds are checked before the code is made ----

def _ready(con, arsenal, n=2):
    from app.sources.sportybet import importer
    ev = future(arsenal, 30)
    for i in range(1, n + 1):
        importer.import_text(con, json.dumps({"bizCode": 10000, "data": game(ev, i)}))
    return ev


def _sel(ev, i, mid="18", spec="total=4", desc="Under 4"):
    m = next(m for m in ev["markets"] if m["id"] == mid and (m.get("specifier") or "") == spec)
    return {"eventId": f"sr:match:{i}", "marketId": mid, "specifier": spec, "outcomeId": next(o["id"] for o in m["outcomes"] if o["desc"] == desc)}


def _moved(ev, i, sel, odds=None):
    g = json.loads(json.dumps(game(ev, i)))
    for m in g["markets"]:
        if m["id"] == sel["marketId"] and (m.get("specifier") or "") == sel["specifier"]:
            for o in m["outcomes"]:
                if o["id"] == sel["outcomeId"]:
                    o.update({"odds": odds} if odds else {"isActive": 0})
    return {"bizCode": 10000, "data": g}


def _make(client, button, sels, answers):
    j = client.post("/codes/make", data={"sel": [json.dumps(s) for s in sels]}).get_json()["id"]
    assert not any("orders/share" in q["url"] for q in button.click()["requests"])          # nothing is made before the check
    for a in answers:
        button.send(j, a)
    return j, button.done(j).get("add") or []


def test_small_moves_go_on(client, con, arsenal, button):
    ev = _ready(con, arsenal)
    a, b = _sel(ev, 1), _sel(ev, 2)
    j, add = _make(client, button, [a, b], [_moved(ev, 1, a, "1.18"), {"bizCode": 10000, "data": game(ev, 2)}])
    assert len(add) == 1 and [s["outcomeId"] for s in json.loads(add[0]["body"])["selections"]] == [a["outcomeId"], b["outcomeId"]]
    button.send(j, {"bizCode": 10000, "data": {"shareCode": "ab12cd", "shareURL": "http://www.sportybet.com/gh/?shareCode=AB12CD&c=gh"}})
    assert button.done(j)["summary"] == "Booking code AB12CD made on SportyBet."
    html = button.status(j)["check_html"]
    assert 'data-copy="AB12CD"' in html and "http://www.sportybet.com/gh/?shareCode=AB12CD" in html and "swapped" not in html
    assert len(store.get_blob(con, "made_code:AB12CD")[0]["picks"]) == 2


def test_a_big_move_swaps_to_a_bet_about_as_likely(client, con, arsenal, button):
    ev = _ready(con, arsenal)
    a, b = _sel(ev, 1), _sel(ev, 2)
    old = store.find_picks(con, [a])[0]["prob"]
    j, add = _make(client, button, [a, b], [_moved(ev, 1, a), {"bizCode": 10000, "data": game(ev, 2)}])
    sels = json.loads(add[0]["body"])["selections"]
    new = next(s for s in sels if s["eventId"] == "sr:match:1")
    assert (new["marketId"], new["specifier"], new["outcomeId"]) != (a["marketId"], a["specifier"], a["outcomeId"])
    assert store.find_picks(con, [{**new, "specifier": new["specifier"] or ""}])[0]["prob"] >= old - bridge.SWAP_CHANCE
    button.send(j, {"bizCode": 10000, "data": {"shareCode": "ab12cd"}})
    button.done(j)
    html = button.status(j)["check_html"]
    assert "was swapped for" in html and "no longer on offer" in html and "https://www.sportybet.com/gh/?shareCode=AB12CD" in html


def test_a_pick_without_a_like_for_like_bet_is_left_out(client, con, arsenal, button, monkeypatch):
    monkeypatch.setattr(bridge, "SWAP_CHANCE", -1)
    ev = _ready(con, arsenal, 1)
    a = _sel(ev, 1)
    j, add = _make(client, button, [a], [_moved(ev, 1, a)])
    html = button.status(j)["check_html"]
    assert add == [] and "No code was made" in html and "about as likely to win" in html


def test_the_ai_chooses_the_swap_and_strict_review_holds(client, con, arsenal, button, monkeypatch):
    ev = _ready(con, arsenal, 1)
    a = _sel(ev, 1)
    store.save_settings(con, groq_key="k", groq_on=True, groq_strict=True)
    say = {"choice": 1}
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **k: json.dumps({"games": [{"id": g["id"], "choice": say["choice"], "reason": "It fits the odds.", "confidence": "medium"}
                                                                                for g in json.loads(m[1]["content"])["games"]]}))
    j, add = _make(client, button, [a], [_moved(ev, 1, a)])
    assert len(add) == 1 and bridge._job(con)["check"][0]["swap"]["seen"]

    def boom(*x, **k):
        raise llm.LLMError("Groq could not be reached")
    client.get("/quick")
    ev = _ready(con, arsenal, 1)
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **k: json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "Fine.", "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]}))
    j = client.post("/codes/make", data={"sel": [json.dumps(a)]}).get_json()["id"]
    button.click()
    con.execute("DELETE FROM llm_cache")
    con.commit()
    monkeypatch.setattr(llm, "_call", boom)
    button.send(j, _moved(ev, 1, a))
    assert "add" not in button.done(j) and "could not check another bet" in button.status(j)["check_html"]


def test_an_old_bookmark_still_makes_codes_but_not_two_round_fetches(client, con, arsenal):
    old = Button(client, con, v="9")
    ev = _ready(con, arsenal, 1)
    client.post("/codes/make", data={"sel": [json.dumps(_sel(ev, 1))]})
    assert [("orders/share" in q["url"]) for q in old.click()["requests"]] == [False, True]
    store.save_settings(con, my_leagues={"fb": {"tids": [PL], "days": 1}})
    client.post("/bridge/my-leagues", data={"sport": "fb", **_days()}, headers=HERE)
    got = old.click()
    assert got["requests"] == [] and "old one" in got["message"]


# ---- one odds range, nothing hidden ----

def test_filters_saved_by_an_older_version_hide_nothing(client, con, arsenal):
    _ready(con, arsenal, 1)
    store.save_settings(con, picks_filters={"fb": {"fam": "corners", "zone": "high", "minp": 95, "dir": "over", "tid": ["x"], "goal": 900, "lo": 1.2, "hi": 10}}, rank_order="pays")
    html = client.get("/quick").get_data(as_text=True)
    assert html.count('<article class="pick') == 1 and "the likeliest to win first" in html and 'name="fam"' not in html and 'name="days"' not in html


def test_long_odds_can_be_asked_for(client, con, arsenal):
    _ready(con, arsenal, 1)
    html = client.get("/quick?f=1&lo=4&hi=8").get_data(as_text=True)
    assert html.count('<article class="pick') == 1 and 4 <= float(re.search(r'data-odds="([\d.]+)"', html).group(1)) <= 8


def test_there_is_one_code_button(client, con, arsenal):
    _ready(con, arsenal, 1)
    html = client.get("/quick").get_data(as_text=True)
    assert "Make a SportyBet booking code from the ticked picks" not in html and html.count('data-cm-queue="/codes/make"') == 1


def test_a_bet_can_be_asked_to_win_often(client, con, arsenal):
    _ready(con, arsenal, 1)
    for w in ("50", "70"):
        html = client.get(f"/quick?f=1&minp={w}").get_data(as_text=True)
        assert float(re.search(r'data-prob="([\d.]+)"', html).group(1)) * 100 >= float(w) and f'<option value="{w}" selected>' in html
    assert '<option value="70" selected>' in client.get("/quick").get_data(as_text=True)          # remembered


def test_the_days_of_the_last_fetch_are_shown_until_they_are_over(client, con):
    day = lambda n: datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=n)
    keep = lambda a, z: store.save_settings(con, my_leagues={"fb": {"tids": [PL], "days": (z - a).days + 1, "from": a.isoformat(), "to": z.isoformat()}})
    keep(day(2), day(3))
    assert bridge.usual_span(con, "fb") == (day(2), day(3))
    keep(day(-1), day(1))
    assert bridge.usual_span(con, "fb") == (day(0), day(1))
    keep(day(-5), day(-4))
    assert bridge.usual_span(con, "fb") == (day(0), day(1))
