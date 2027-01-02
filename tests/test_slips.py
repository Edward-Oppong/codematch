"""Codes and target odds (Eddie, 29 Dec 2026): he says how many codes, sees the games they share, fills a slip with the safest, common ground or most picked
bets, and audits or fixes each code. And he writes total odds and gets the games and bets for them."""
import json
import pathlib
import re
import time
from urllib.parse import unquote

import pytest

from app import store
from app.analysis import bet_types, llm, shared, target
from app.db import connect
from app.routes import bridge, slips
from conftest import future
from test_bet_types import _put
from test_calendar import HERE
from test_workflow import Button

pytestmark = pytest.mark.strong
HUB = json.loads((pathlib.Path(__file__).parent / "fixtures" / "codehub.json").read_text(encoding="utf-8"))
HUB = HUB if isinstance(HUB, dict) else {"bizCode": 10000, "data": HUB}


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


@pytest.fixture
def hub():
    """SportyBet's own list of 20 codes, with its games moved to the coming days."""
    h, now = json.loads(json.dumps(HUB)), int(time.time() * 1000)
    ids = sorted({d["eventId"] for x in h["data"] for d in x["shareCodeDetail"]})
    for x in h["data"]:
        for d in x["shareCodeDetail"]:
            d["startTime"] = now + (20 + ids.index(d["eventId"])) * 3600000
    return h


def _get(client, con, hub, arsenal, games=True, **f):
    b = Button(client, con)
    r = client.post("/slips/fetch", data={"how": "hub", "n": 16, **f}, headers=HERE).get_json()
    asked = b.click()["requests"]
    b.send(r["id"], hub)
    add = b.done(r["id"]).get("add") or []
    names = {d["eventId"]: d for x in hub["data"] for d in x["shareCodeDetail"]}
    for q in add if games else ():
        d = names[unquote(q["url"].split("eventId=")[1])]
        b.send(r["id"], {"bizCode": 10000, "data": {**arsenal, "eventId": d["eventId"], "homeTeamName": d["homeTeamName"], "awayTeamName": d["awayTeamName"], "estimateStartTime": d["startTime"]}})
    end = b.done(r["id"]) if add else {}
    return asked, add, end, b.status(r["id"])


# ---- as many codes as asked for ----

def test_he_gets_the_number_of_codes_he_asked_for_from_small_to_big(client, con, hub, arsenal):
    asked, add, end, s = _get(client, con, hub, arsenal, n=6)
    assert {re.search(r"odds.*", q["label"]).group(0) for q in asked} == {"odds 1 to 10", "odds 10 to 100", "odds from 100"}
    kept = store.get_blob(con, slips.SET)[0]["codes"]
    assert len(kept) == 6 and {c["code"] for c in store.codes(con)} == set(kept)              # the others are not kept
    odds = []
    for c in kept:
        o = 1
        for l in store.load_legs(con, c):
            o *= l["odds"]
        odds.append(o)
    assert sum(o < 10 for o in odds) == 3 and sum(o >= 10 for o in odds) == 3
    assert "6 codes in" in end["summary"] and "fetched with every market" in end["summary"] and s["redirect_to"] == "/slips"
    seen = [e for c in kept for e in {l["event_id"] for l in store.load_legs(con, c)}]
    games = {e for e in seen if seen.count(e) >= 2}                                           # one code's own games come when its fix is opened
    assert {unquote(q["url"].split("eventId=")[1]) for q in add} == games                     # only the games of the codes that stay


def test_too_few_codes_is_said_and_saved_ones_are_never_deleted(client, con, hub, arsenal):
    store.save_code(con, "MINE22", [{"sel_key": "x", "event_id": "sr:match:9", "match": "A v B", "league": "x", "market": "1X2", "pick": "Home", "odds": 2.0, "start_ms": 1}])
    _, _, end, _ = _get(client, con, hub, arsenal, n=50)
    assert "16 codes in, all SportyBet has of the 50 asked for" in end["summary"] and store.load_legs(con, "MINE22")


def test_a_wrong_number_or_no_code_is_said(client):
    bad = lambda **d: client.post("/slips/fetch", data=d, headers=HERE)
    assert bad(how="hub", n="0").status_code == 400 and "from 1 to 500" in bad(how="hub", n="501").get_json()["error"]
    assert bad(how="paste", codes="??").status_code == 400


def test_odds_he_names_are_the_only_ones_asked_for(client, con):
    client.post("/slips/fetch", data={"how": "hub", "n": 10, "omin": 20, "omax": 5, "lmin": 3, "lmax": 6}, headers=HERE)
    for q in bridge._job(con)["requests"]:
        b = json.loads(q["body"])
        assert b["oddsFilter"] == [5, 20] and b["foldsFilter"] == [3, 6]


def test_an_empty_answer_says_so_and_goes_nowhere(client, con, hub, arsenal):
    s = _get(client, con, {"bizCode": 10000, "data": []}, arsenal)[3]
    assert s["nothing"] and "redirect_to" not in s and "no booking code that fits" in s["msgs"][-1][1]


def test_fetching_codes_spends_nothing_of_the_ai(client, con, hub, arsenal, monkeypatch):
    monkeypatch.setattr(llm, "_call", lambda *a, **k: 1 / 0)
    store.save_settings(con, groq_key="k", groq_on=True)
    _get(client, con, hub, arsenal)
    for u in ("/slips", "/slips?view=games", "/slips/fix"):
        assert client.get(u, follow_redirects=True).status_code == 200
    assert llm.used_today(con)["groq"]["requests"] == 0


# ---- the games they share ----

def test_each_shared_game_has_its_three_answers(client, con, hub, arsenal):
    _get(client, con, hub, arsenal)
    games = shared.compare(con, store.load_all_legs(con), int(time.time() * 1000))
    assert len(games) == 10 and [g["n_codes"] for g in games] == sorted((g["n_codes"] for g in games), reverse=True)
    for g in games:
        by = {t: o for o in g["options"] for t in o["tags"]}
        chosen = [o for o in g["options"] if o["n"]]
        assert by["safest"]["prob"] == max(o["prob"] for o in chosen)
        if "popular" in by:
            assert by["popular"]["n"] == max(o["n"] for o in chosen) >= 2
        else:
            assert all(o["n"] == 1 for o in chosen)
        if "common" in by:
            assert by["common"]["odds"] >= shared.MIN_ODDS
    html = client.get("/slips?view=games").get_data(as_text=True)
    assert all(f'data-tick="{t}"' in html for t in ("safest", "common", "popular")) and html.count('class="card shared"') == 10
    assert "not what wins" in html


def test_target_odds_over_the_shared_games(client, con, hub, arsenal):
    _get(client, con, hub, arsenal)
    html = client.get("/slips?view=games&odds=5").get_data(as_text=True)
    on = re.findall(r'data-odds="([\d.]+)"[^>]* checked', html)
    total = 1
    for o in on:
        total *= float(o)
    assert len(on) >= 2 and total >= 5 * target.TOL and "likeliest way to 5" in html
    assert "can&#39;t reach" in client.get("/slips?view=games&odds=9999&min=6").get_data(as_text=True) or "can't reach" in client.get("/slips?view=games&odds=9999&min=6").get_data(as_text=True)


def test_games_that_started_are_not_offered(con, client, hub, arsenal):
    _get(client, con, hub, arsenal)
    con.execute("UPDATE selections SET start_ms=1")
    con.commit()
    assert shared.compare(con, store.load_all_legs(con), int(time.time() * 1000)) == []
    assert client.get("/slips/fix").headers["Location"].endswith("/slips")


# ---- fixing a code ----

def _leg(mid, market, pick, odds, oid, prob, spec="", ms=None):
    return {"event_id": "sr:match:1", "match": "Arsenal v Leeds United", "league": "PL", "market": market, "pick": pick, "odds": odds, "prob": prob, "market_id": mid, "specifier": spec,
            "outcome_id": oid, "start_ms": ms or int(time.time() * 1000) + 9 * 3600000, "sel_key": f"sr:match:1|{mid}|{spec}|{oid}", "sport_id": "sr:sport:1"}


@pytest.fixture
def game(con, arsenal):
    _put(con, future(arsenal, 30), 1)
    now = int(time.time() * 1000)
    return shared.options_of(con, {"sr:match:1"}, now), now, arsenal


def _dear(con, arsenal, starts):
    """A bet of the saved game that costs a lot and starts with these words."""
    for m in arsenal["markets"]:
        if m["id"] == "35":                                                                 # who wins and both teams score
            for o in m["outcomes"]:
                if o["desc"].startswith(starts):
                    return _leg("35", m["desc"], o["desc"], float(o["odds"]), o["id"], float(o["probability"]), m.get("specifier") or "")


def test_a_cheap_pick_stays_and_a_dear_one_is_swapped_never_for_the_other_team(con, game):
    by_game, now, ev = game
    m = next(m for m in ev["markets"] if m["id"] == "1")
    home = _leg("1", "1X2", "Home", float(m["outcomes"][0]["odds"]), m["outcomes"][0]["id"], .69)
    d = shared.repair(con, [home], by_game, now, "odds")
    assert d["rows"][0]["act"] == "keep" and d["changed"] == 0 and d["before"] == d["after"]
    leg = _dear(con, ev, "Away")
    for aim in ("chance", "odds"):
        r = shared.repair(con, [leg], by_game, now, aim)["rows"][0]
        assert r["act"] == "swap" and r["cost"] > shared.KEEP and r["new"]["cost"] <= shared.KEEP and r["new"]["prob"] >= r["prob"]
        assert "Arsenal to win" not in r["new"]["say"]
        if aim == "chance":
            assert r["new"]["prob"] >= bet_types.SURE
    close, sure = (shared.repair(con, [leg], by_game, now, a)["after"]["odds"] for a in ("odds", "chance"))
    assert close > sure


def test_no_swap_can_lose_to_the_pick_it_replaces_by_backing_the_other_side(con, game):
    by_game, now, ev = game
    for c in by_game["sr:match:1"]:
        for label, side in (("1X2: Away", "home"), ("1X2: Home", "away")):
            if shared._fits(c, None, label, "Arsenal v Leeds United") is not None:
                assert shared._side(c["label"], "Arsenal v Leeds United") != side


def test_started_and_unknown_games_are_told_apart(con, game):
    by_game, now, _ = game
    old = _leg("1", "1X2", "Home", 1.43, "1", .69, ms=now - 1000)
    other = {**_leg("1", "1X2", "Home", 1.43, "1", .69), "event_id": "sr:match:77", "prob": .85}
    d = shared.repair(con, [old, other], by_game, now)
    assert [r["act"] for r in d["rows"]] == ["out", "unknown"] and d["started"] == 1 and d["unknown"] == 1


def test_the_fix_page_offers_each_fixed_code_and_both_ways(client, con, hub, arsenal):
    _get(client, con, hub, arsenal)
    html = client.get("/slips").get_data(as_text=True)
    assert html.count("Make the fixed code") >= 1 and "Swap" in html and "Suggested codes" in html
    code = store.get_blob(con, slips.SET)[0]["codes"][0]
    one = client.get(f"/slips/fix?code={code}&aim=odds").get_data(as_text=True)
    assert "Fix to total odds" in one and one.count('class="card fixed"') == 1 and f"Fix {code}" in one
    assert client.get(f"/check/{code}").status_code == 200
    assert "Nothing to fix" in client.get("/slips/fix?code=NOPE99").get_data(as_text=True)


def test_the_old_code_pages_lead_to_the_one_page(client):
    for u, to in (("/", "/quick"), ("/codes", "/slips"), ("/check", "/slips"), ("/codes/hub", "/slips"), ("/codes/fixtures", "/slips?view=games"), ("/codes/batch-surgeon", "/slips/fix")):
        assert client.get(u).headers["Location"] == to


# ---- total odds he wants ----

def _pool(con, arsenal, n=4):
    for i in range(1, n + 1):
        ev = future(arsenal, 20 + i)
        _put(con, {**ev, "homeTeamName": f"Alpha{i}", "awayTeamName": f"Beta{i}"}, i)


def test_target_odds_bring_games_and_bets(client, con, arsenal):
    _pool(con, arsenal)
    html = client.get("/build?odds=3").get_data(as_text=True)
    odds = [float(x) for x in re.findall(r'data-odds="([\d.]+)"', html)]
    total = 1
    for o in odds:
        total *= o
    assert total >= 3 * target.TOL and len(set(re.findall(r'data-game="([^"]+)"', html))) == len(odds) and "Other ways" in html
    assert all(float(p) >= .6 for p in re.findall(r'data-prob="([\d.]+)"', html))
    four = client.get("/build?odds=3&picks=4").get_data(as_text=True)
    assert four.count('<article class="pick') == 4
    assert "can&#39;t reach" in client.get("/build?odds=5000").get_data(as_text=True) or "can't reach" in client.get("/build?odds=5000").get_data(as_text=True)


def test_a_pick_the_ai_leaves_out_gives_way_to_another_game(client, con, arsenal, monkeypatch):
    _pool(con, arsenal, 6)
    store.save_settings(con, groq_key="k", groq_on=True)
    first, seen = [], []

    def answer(cfg, m, **k):
        games = json.loads(m[1]["content"])["games"]
        seen.extend(g["id"] for g in games)
        if not first:
            first.append(games[0]["id"])
        return json.dumps({"games": [{"id": g["id"], "choice": None if g["id"] == first[0] else 1, "reason": "The odds speak against it." if g["id"] == first[0] else "Fine.",
                                      "confidence": "high"} for g in games]})
    monkeypatch.setattr(llm, "_call", answer)
    monkeypatch.setattr(llm, "_trust_rules", lambda v, g, mode="safe": v)
    html = client.get("/build?odds=2.5").get_data(as_text=True)
    assert "The AI left out" in html and f'data-game="{first[0]}"' not in html


def test_wrong_input_and_no_games_are_said(client):
    assert "over 1" in client.get("/build?odds=0.5").get_data(as_text=True)
    assert "after the last" in client.get("/build?odds=3&from=30/12/2026&to=29/12/2026").get_data(as_text=True)
    assert "No fetched games" in client.get("/build?odds=3").get_data(as_text=True)
    assert "You have none coming up yet, so press" in client.get("/build").get_data(as_text=True)
