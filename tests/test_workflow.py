"""The workflow agreed on 29 Dec 2026: set up once, a fresh list of leagues, one bookmark click a session, odds checked before a code is made."""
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


# ---- the league list is fetched fresh, never remembered (Eddie, 29 Dec 2026: new tournaments come up) ----

CUP = "sr:tournament:900"


def _list(client, button, ev, *more):
    """Press Get today's leagues and let the button answer: the Premier League, and more leagues."""
    r = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()
    j = button.click()
    assert len(j["requests"]) == 1 and "pcUpcomingEvents" in j["requests"][0]["url"]
    obj = _cal(ev, [1])
    for n, (tid, name) in enumerate(more, 50):
        obj["data"]["tournaments"].append({"id": tid, "name": name, "categoryName": "International", "events": [listed(ev, n, league=tid)]})
    obj["data"]["totalNum"] = 1 + len(more)
    button.send(r["id"], obj)
    button.done(r["id"])
    return client.get("/quick?step=2").get_data(as_text=True)


def test_the_list_comes_first_then_the_picks(client, con, arsenal, button):
    ev = future(arsenal, 30)
    html = client.get("/quick").get_data(as_text=True)
    assert "Get today&#39;s leagues" in html or "Get today's leagues" in html
    assert 'name="tid"' not in html
    html = _list(client, button, ev)
    assert f'value="{PL}"' in html and 'id="get-ticked"' in html
    r = client.post("/bridge/fetch-leagues", data={"sport": "fb", "tid": [PL], **_days(ev["estimateStartTime"])}, headers=HERE).get_json()
    button.click()
    button.send(r["id"], {"bizCode": 10000, "data": game(ev, 1)})
    assert "1 game in" in button.done(r["id"])["summary"] and "step=3" in button.status(r["id"])["redirect_to"]
    html = client.get("/quick").get_data(as_text=True)
    assert html.count('<article class="pick') == 1
    assert not re.search(r'name="tid"[^>]*checked', html)                                    # no league is ticked for him
    assert "my_leagues" not in store.settings(con)


def test_the_list_opens_a_match_page_so_one_click_is_enough(client, con, arsenal, button):
    first = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()
    assert not first.get("url")                                                             # nothing known yet: the ordinary page
    _list(client, button, future(arsenal, 30))
    con.execute("DELETE FROM blobs WHERE key='sr_token'")
    con.commit()
    r = client.post("/bridge/calendar", data={"sport": "fb"}, headers=HERE).get_json()
    assert "sr:match:1" in r["url"] and r["need_pass"]
    assert button.click()["want_stats"]


def test_an_old_list_must_be_fetched_again(client, con, arsenal, button):
    ev = future(arsenal, 30)
    assert 'name="tid"' in _list(client, button, ev)
    con.execute("UPDATE fixtures SET seen_at=seen_at-3700")
    meta = store.get_blob(con, "calendar:sr:sport:1")[0]
    store.put_blob(con, "calendar:sr:sport:1", "meta", {**meta, "started": meta["started"] - 3700})
    con.commit()
    html = client.get("/quick").get_data(as_text=True)
    assert 'name="tid"' not in html and "Get today" in html


def test_a_new_tournament_is_shown_and_marked(client, con, arsenal, button):
    ev = future(arsenal, 30)
    assert 'class="new"' not in _list(client, button, ev)                                     # the first list: nothing to compare with
    con.execute("UPDATE fixtures SET seen_at=seen_at-10")
    old = store.get_blob(con, "leagues_seen:sr:sport:1")[0]
    store.put_blob(con, "leagues_seen:sr:sport:1", "meta", {**old, "started": 1})
    con.commit()
    html = _list(client, button, ev, (CUP, "New Cup"))
    chip = lambda tid: re.search(r'<label class="lg-chip"(?:(?!</label>).)*value="' + tid + r'"(?:(?!</label>).)*</label>', html, re.S).group(0)
    assert 'class="new"' in chip(CUP) and 'class="new"' not in chip(PL)
    from app import fixtures
    fixtures.finish(con, "sr:sport:1")                                                         # the same list again changes nothing
    assert fixtures.new_leagues(con, "sr:sport:1") == {CUP}


def test_remembered_leagues_of_an_older_version_are_not_used(client, con, arsenal, button):
    store.save_settings(con, my_leagues={"fb": {"tids": [PL], "days": 1}})
    assert "checked" not in "".join(re.findall(r'<input type="checkbox" name="tid"[^>]*>', _list(client, button, future(arsenal, 30))))
    assert client.post("/bridge/my-leagues", data={"sport": "fb", **_days()}, headers=HERE).status_code == 404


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

@pytest.fixture
def agrees(con, monkeypatch):
    """The AI is on and takes the first bet it is given: no code is made without it."""
    store.save_settings(con, groq_key="k", groq_on=True)
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **k: json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "It fits the odds.", "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]}))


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


def test_small_moves_go_on(client, con, arsenal, button, agrees):
    ev = _ready(con, arsenal)
    a, b = _sel(ev, 1), _sel(ev, 2)
    j, add = _make(client, button, [a, b], [_moved(ev, 1, a, "1.18"), {"bizCode": 10000, "data": game(ev, 2)}])
    assert len(add) == 1 and [s["outcomeId"] for s in json.loads(add[0]["body"])["selections"]] == [a["outcomeId"], b["outcomeId"]]
    button.send(j, {"bizCode": 10000, "data": {"shareCode": "ab12cd", "shareURL": "http://www.sportybet.com/gh/?shareCode=AB12CD&c=gh"}})
    assert button.done(j)["summary"] == "Booking code AB12CD made on SportyBet."
    html = button.status(j)["check_html"]
    assert 'data-copy="AB12CD"' in html and "http://www.sportybet.com/gh/?shareCode=AB12CD" in html and "swapped" not in html
    assert len(store.get_blob(con, "made_code:AB12CD")[0]["picks"]) == 2


def test_a_big_move_swaps_to_a_bet_about_as_likely(client, con, arsenal, button, agrees):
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


def test_a_pick_without_a_like_for_like_bet_is_left_out(client, con, arsenal, button, monkeypatch, agrees):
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


def test_an_old_bookmark_still_makes_codes(client, con, arsenal, agrees):
    old = Button(client, con, v="9")
    ev = _ready(con, arsenal, 1)
    client.post("/codes/make", data={"sel": [json.dumps(_sel(ev, 1))]})
    assert [("orders/share" in q["url"]) for q in old.click()["requests"]] == [False, True]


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
    assert '<option value="70" selected>' not in client.get("/quick").get_data(as_text=True)      # not remembered


def test_the_days_of_the_last_fetch_are_shown_until_they_are_over(client, con):
    day = lambda n: datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=n)
    keep = lambda a, z: store.save_settings(con, last_days={"fb": {"from": a.isoformat(), "to": z.isoformat()}})
    keep(day(2), day(3))
    assert bridge.usual_span(con, "fb") == (day(2), day(3))
    keep(day(-1), day(1))
    assert bridge.usual_span(con, "fb") == (day(0), day(1))
    keep(day(-5), day(-4))
    assert bridge.usual_span(con, "fb") == (day(0), day(1))


# ---- days and number of games in the filter row (Eddie, 29 Dec 2026) ----

def test_the_filter_row_takes_a_range_of_days(client, con, arsenal):
    _ready(con, arsenal, 1)
    day = lambda n: f"{datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=n):%d/%m/%Y}"
    n = lambda a, z: client.get("/quick", query_string={"f": 1, "from": a, "to": z}).get_data(as_text=True)
    html = n(day(0), day(5))
    assert html.count('<article class="pick') == 1 and f'name="from" value="{day(0)}"' in html and f'name="to" value="{day(5)}"' in html
    assert n(day(5), day(0)).count('<article class="pick') == 1                                # the wrong way round is no problem
    assert n(day(20), day(22)).count('<article class="pick') == 0
    assert client.get("/quick?f=1&from=rubbish").status_code == 200


def test_there_is_no_number_of_games_to_choose_or_reach(client, con, arsenal):
    """Eddie, 30 Dec 2026: "as long as the games are good, it should process them"."""
    from app.sources.sportybet import importer
    from test_calendar import dear
    store.save_settings(con, how_many={"fb": 10})                                             # left by an older version
    for i in range(1, 32):
        ev = future(dear(arsenal) if i > 28 else arsenal, 30)
        importer.import_text(con, json.dumps({"bizCode": 10000, "data": {**game(ev, i), "homeTeamName": f"Alpha{i}", "awayTeamName": f"Beta{i}"}}))
    html = client.get("/quick?f=1&show=10").get_data(as_text=True)
    assert html.count('<article class="pick') == 28 and "Games to look at" not in html and "31 games checked, 28 with a good bet." in html
    assert "3 games left out: every bet there costs more than 7 per 100." in html


def test_when_no_game_is_good_nothing_is_shown_and_it_says_why(client, con, arsenal):
    from app.sources.sportybet import importer
    from test_calendar import dear
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": game(future(dear(arsenal), 30), 1)}))
    html = client.get("/quick?f=1").get_data(as_text=True)
    assert html.count('<article class="pick') == 0 and "No good bet in these games." in html
