"""Today's 'Worth a stake' view: only picks that beat the price by more than our own possible error."""
import json
import time

import pytest

from app import store
from app.analysis import edge, today
from app.db import connect
from app.routes import bridge
from conftest import future, make_league, upload
from test_reasoning import _seed_sportradar_stats

DAY = 86400000


def _games(con):
    now = int(time.time() * 1000)
    return today.games_with_candidates(con, "fb", now, now + 7 * DAY)


@pytest.fixture
def con(client, app, arsenal):
    ev = future(arsenal, 3)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps({"bizCode": 10000, "data": ev}))
    return connect(app.config["DB_PATH"])


def _c(**k):
    return {"odds": 2.0, "prob": 0.5, "adjusted": 0.55, "push": 0, "basis": "prices and stats", "kelly": 0.02, "est_error": 0.03,
            "score": 0.1, "label": "x", **k}


def test_with_stats_the_choice_beats_the_price_and_the_error(con):
    _seed_sportradar_stats(con)
    [(_, cands)] = _games(con)
    c = today.choose(cands, "value")
    assert c["adjusted"] - (1 - c["push"]) / c["odds"] > c["est_error"] and edge.numbers(c)["share"] > 0
    assert all(edge.numbers(x)["share"] > 0 for x in today.shortlist(cands, "value"))


def test_without_stats_nothing_is_claimed(con):
    store.save_settings(con, need_stats=False)
    [(_, cands)] = _games(con)
    assert cands and today.choose(cands, "value") is None and today.closest(_games(con)) == []


def test_no_stake_when_the_edge_is_inside_our_error():
    e = edge.numbers(_c(kelly=0.0))
    assert e["ev"] > 0 and e["share"] == 0 and "smaller than our own possible error" in e["note"]


def test_a_huge_edge_does_not_beat_a_sensible_likelier_one():
    wild = _c(label="wild", odds=4.0, prob=0.25, adjusted=0.40, kelly=0.05)
    sane = _c(label="sane", odds=1.6, prob=0.62, adjusted=0.68, kelly=0.03)
    assert today.choose([wild, sane], "value")["label"] == "sane"


def test_closest_says_the_price_that_would_be_enough():
    c = _c(match="A v B", odds=1.8, adjusted=0.55, kelly=0.0)
    [n] = today.closest([({}, [c])])
    assert abs(n["needs"] - 1 / 0.52) < 1e-9
    at = {**c, "odds": n["needs"] + 0.01}
    assert at["adjusted"] - 1 / at["odds"] > at["est_error"]


def test_the_page_shows_them_with_a_small_stake_until_proven(client, app, con):
    _seed_sportradar_stats(con)
    store.save_settings(con, bankroll=1000)
    html = client.get("/quick?mode=value&days=3").get_data(as_text=True)
    assert "Arsenal v Leeds United" in html and "not proven yet: 0 of the 100" in html
    with app.test_request_context():
        e = app.jinja_env.globals["edge_of"](_c(kelly=0.05, adjusted=0.7))
    assert e["share"] == edge.UNPROVEN_CAP and e["cash"] == 10.0
    assert "worth a stake.</b>" in client.get("/quick?mode=safe&days=3").get_data(as_text=True)


def test_the_page_says_so_when_there_is_nothing(client, con, monkeypatch):
    monkeypatch.setattr(today, "closest", lambda games, k=3: [_c(match="A v B", home="A", away="B", label="Total: Over 1.5", needs=2.1)])
    store.save_settings(con, need_stats=False)
    html = client.get("/quick?mode=value&days=3").get_data(as_text=True)
    assert "Nothing is worth a stake right now" in html and "needs 2.1" in html


def test_a_stats_fetch_ends_on_the_picks_worth_a_stake(client, app, con):
    k = bridge.key(con)
    bridge._save(con, {"id": "s1", "label": "s", "requests": [], "created": int(time.time()), "status": "fetching", "received": 0,
                       "failed": 0, "msgs": [], "stats_job": True, "sr_received": 2, "sr_queued": ["u"]})
    client.post(f"/bridge/done?job=s1&k={k}&failed=0", headers={"Origin": "https://www.sportybet.com"})
    assert client.get("/bridge/status?job=s1").get_json()["redirect_to"] == "/quick?mode=value"
    assert store.settings(connect(app.config["DB_PATH"]))["mode"] == "value"
    assert client.get("/build?picks=2").status_code == 200


@pytest.mark.parametrize("games,extras", [(5, True), (60, False)])
def test_a_big_stats_fetch_asks_only_for_what_decides(client, con, monkeypatch, games, extras):
    base = bridge.GISMO_BASE
    monkeypatch.setattr(bridge, "_sr_add_for_event", lambda c, t, j: [
        {"label": "f", "url": f"{base}/stats_team_lastx/1", "sr_gismo": True}, {"label": "l", "url": f"{base}/stats_team_usuallineup/1/2", "sr_gismo": True}])
    bridge._save(con, {"id": "b1", "label": "s", "requests": [], "created": int(time.time()), "status": "fetching", "received": 0,
                       "failed": 0, "msgs": [], "stats_job": True, "sr_queued": [f"{base}/stats_match_stats/{i}" for i in range(games)]})
    r = client.post(f"/bridge/import?job=b1&k={bridge.key(con)}", headers={"Origin": "https://www.sportybet.com"}, data="{}").get_json()
    kinds = {q["label"] for q in r["add"]}
    assert "f" in kinds and ("l" in kinds) == extras


# ---- the second supervisor's trouble is named, and the referee stands in ----

def _two(app, monkeypatch, call, models="think:free,ref:free"):
    from app.analysis import council
    from test_groq_judge import GROQ0, _cgame, _council_setup
    con = _council_setup(app, models)
    monkeypatch.setattr(council, "_call", call)
    out, note = council.apply(con, [_cgame()], "safe", GROQ0)
    row = con.execute("SELECT state, detail FROM activity WHERE kind='council' ORDER BY id DESC").fetchone()
    return out, note, row


def test_a_silent_second_supervisor_is_red_with_the_reason(app, monkeypatch):
    from app.analysis import council

    def empty(*a):
        raise council.CouncilError("it sent back an empty answer")
    _, note, row = _two(app, monkeypatch, empty, "think:free")
    assert "think: it sent back an empty answer" in note and row["state"] == "error" and "empty answer" in row["detail"]


def test_the_referee_stands_in(app, monkeypatch):
    from app.analysis import council

    def call(cfg, model, messages):
        if model == "think:free":
            return "I think so"
        return json.dumps({"games": [{"id": "g1", "choice": 1, "reason": "fine", "confidence": "medium"}]})
    out, note, row = _two(app, monkeypatch, call)
    assert "ref stood in" in note and row["state"] == "done" and "Groq and ref agreed" in out["g1"]["reason"]


def test_an_empty_or_refused_reply_from_openrouter_is_named(monkeypatch):
    import io
    from app.analysis import council
    for body, says in (({"choices": [{"message": {"content": None}}]}, "empty answer"), ({"error": {"code": 429}}, "free limit")):
        monkeypatch.setattr(council.urllib.request, "urlopen", lambda *a, _b=body, **k: io.BytesIO(json.dumps(_b).encode()))
        with pytest.raises(council.CouncilError, match=says):
            council._call({"key": "x"}, "m", [])


# ---- there is always something on offer, honestly named ----

def _more(con, arsenal, hours, eid):
    ev = future(arsenal, hours)
    ev["eventId"] = eid
    store.save_event(con, ev)


def test_the_best_on_offer_is_shown_and_named_when_nothing_beats_the_price(client, con, monkeypatch):
    _seed_sportradar_stats(con)
    monkeypatch.setitem(today._BAND, "value", lambda c: False)
    html = client.get("/quick?mode=value&days=3").get_data(as_text=True)
    assert "Best bets on offer" in html and "None of these beat SportyBet" in html
    assert 'name="sel"' in html and "Nothing is worth a stake right now" not in html


def test_the_best_on_offer_is_the_cheapest_likely_pick():
    a, b, c = _c(event_id="1", label="a", odds=1.5, prob=0.63, adjusted=0.65), _c(event_id="1", label="b", odds=1.5, prob=0.6, adjusted=0.6), \
        _c(event_id="1", label="c", odds=3.0, prob=0.3, adjusted=0.4)
    assert today.best_available([({}, [a, b, c])])["1"]["label"] == "a"
    assert today.best_available([({}, [_c(basis="prices only")])]) == {}


def test_it_looks_at_the_next_days_when_today_has_none(client, app, arsenal, monkeypatch):
    c2 = connect(app.config["DB_PATH"])
    _more(c2, arsenal, 40, "sr:match:900")
    _seed_sportradar_stats(c2)
    html = client.get("/quick?mode=value").get_data(as_text=True)
    assert "so these are from the next 3 days" in html and 'name="sel"' in html


def test_the_best_on_offer_still_goes_to_the_supervisor(client, con, monkeypatch):
    from app.analysis import llm
    _seed_sportradar_stats(con)
    monkeypatch.setitem(today._BAND, "value", lambda c: False)
    asked = []
    monkeypatch.setattr(llm, "active", lambda c: True)
    monkeypatch.setattr(llm, "judge", lambda c, facts, mode, task="pick": (asked.append(task) or {f["id"]: {"choice": None, "reason": "key player out", "confidence": "medium"} for f in facts}, None))
    html = client.get("/quick?mode=value&days=3").get_data(as_text=True)
    assert asked == ["slip"] and "key player out" in html and 'name="sel"' not in html
