"""No pick is shown on Value Singles until a supervisor has decided it, and every game gets decided."""
import json
import re
import threading
import time

import pytest

from app import store
from app.analysis import council, llm, review
from app.db import connect
from app.routes import activity
from conftest import future, upload


@pytest.fixture
def con(app):
    c = connect(app.config["DB_PATH"])
    store.save_settings(c, groq_key="k", groq_on=True, groq_research=False)
    return c


def _g(n):
    o = lambda i: {"say": f"o{i}", "label": f"L{i}", "odds": 1.5, "our_estimate": 0.68, "break_even": 0.667, "bookmaker_chance": 0.65}
    return [{"id": f"g{i}", "match": f"H{i} v A{i}", "basis": "prices and stats", "stats": {"found": True}, "options": [o(1), o(2)]} for i in range(n)]


def _groq(monkeypatch, answer):
    """answer(game, how many in the batch, call number) -> dict, or None to skip the game in the reply."""
    calls = []

    def call(cfg, messages, **k):
        games = json.loads(messages[1]["content"])["games"]
        calls.append([g["id"] for g in games])
        got = [answer(g, len(games), len(calls)) for g in games]
        return json.dumps({"games": [{"id": g["id"], **a} for g, a in zip(games, got) if a]})
    monkeypatch.setattr(llm, "_call", call)
    return calls


KEEP = {"choice": 1, "reason": "fine", "confidence": "medium"}


def test_games_skipped_in_the_reply_are_asked_again(con, monkeypatch):
    calls = _groq(monkeypatch, lambda g, size, n: None if size > 2 and g["id"] in ("g1", "g2") else KEEP)
    out, note = review.complete(con, _g(5), "value")
    assert len(out) == 5 and note is None and ["g1", "g2"] in calls


def test_an_unsure_answer_is_a_decision_the_second_time(con, monkeypatch):
    _groq(monkeypatch, lambda g, size, n: {"choice": None, "reason": "", "confidence": "low"} if g["id"] == "g0" else KEEP)
    out, note = review.complete(con, _g(3), "value")
    assert note is None and out["g0"]["choice"] == 0 and out["g0"]["confidence"] == "low" and "system's own pick stays" in out["g0"]["reason"]


def test_passes_that_stand_on_a_stat_are_believed_the_first_time(con, monkeypatch):
    calls = _groq(monkeypatch, lambda g, size, n: {"choice": None, "reason": "key player out", "confidence": "high"})
    out, note = review.complete(con, _g(3), "value")
    assert note is None and len(out) == 3 and all(v["choice"] is None for v in out.values()) and len(calls) == 1


def test_a_used_up_limit_is_waited_for(con, monkeypatch):
    naps = []

    def answer(g, size, n):
        if n == 2:
            raise llm.LLMError("Groq's free limit is used up for now", wait=60)
        return KEEP
    _groq(monkeypatch, answer)

    def sleep(s):
        naps.append(s)
        store.save_settings(con, groq_pause_until=0)
    n = llm.BATCH + 3
    seen = []
    out, note = review.complete(con, _g(n), "value", wait=True, sleep=sleep, progress=lambda d, t: seen.append((d, t)))
    assert len(out) == n and note is None and len(naps) == 1 and naps[0] > 50 and seen[-1] == (n, n)
    out, note = review.saved(con, _g(n), "value"), None
    assert len(out) == n                                                 # all kept, so the page opens at once


def test_a_long_rest_is_not_waited_for_and_nothing_is_faked(con, monkeypatch):
    def answer(g, size, n):
        raise llm.LLMError("Groq's free limit is used up for now", wait=5 * 3600)
    _groq(monkeypatch, answer)
    out, note = review.complete(con, _g(2), "value", wait=True, sleep=lambda s: pytest.fail("should not wait"))
    assert out == {} and "used up until" in note


def test_the_second_supervisor_decides_alone_when_groq_cannot(con, monkeypatch):
    store.save_settings(con, or_key="or-test", or_models="team/helper:free", council_on=True)

    def answer(g, size, n):
        raise llm.LLMError("Groq could not be reached")
    _groq(monkeypatch, answer)
    monkeypatch.setattr(council, "_call", lambda cfg, model, msgs: json.dumps(
        {"games": [{"id": g["id"], "choice": 2, "reason": "better", "confidence": "medium"} for g in json.loads(msgs[1]["content"])["games"]]}))
    out, note = review.complete(con, _g(3), "value")
    assert note is None and len(out) == 3 and all(v["by"] == "helper" and v["choice"] == 1 for v in out.values())


def test_a_finished_review_costs_nothing_on_reload(con, monkeypatch):
    store.save_settings(con, or_key="or-test", or_models="team/helper:free", council_on=True)
    calls = _groq(monkeypatch, lambda g, size, n: KEEP)
    spent = []
    monkeypatch.setattr(council, "_call", lambda cfg, model, msgs: spent.append(1) or json.dumps(
        {"games": [{"id": g["id"], "choice": 2, "reason": "better", "confidence": "medium"} for g in json.loads(msgs[1]["content"])["games"]]}))
    first, _ = review.complete(con, _g(2), "value")
    a, b = len(calls), len(spent)
    again, _ = review.complete(con, _g(2), "value")
    assert again == first and (len(calls), len(spent)) == (a, b) and b == 0


# ---- the page ----

def _two(client, con, arsenal):
    for i in range(2):
        ev = future(arsenal, 5 + i)
        ev.update(eventId=f"sr:match:50{i}", homeTeamName=f"Home{i}", awayTeamName=f"Away{i}")
        upload(client, json.dumps({"bizCode": 10000, "data": ev}))


def test_only_decided_games_are_picks(client, con, arsenal, monkeypatch):
    _two(client, con, arsenal)

    def call(cfg, messages, **k):
        games = [g for g in json.loads(messages[1]["content"])["games"] if g["match"].startswith("Home0")]
        return json.dumps({"games": [{"id": g["id"], **KEEP} for g in games]})
    monkeypatch.setattr(llm, "_call", call)
    html = client.get("/quick").get_data(as_text=True)
    assert html.count('<article class="pick') == 1 and "1 game could not be decided by the AI, so it is not shown as a pick" in html
    assert "<p>Home1 v Away1</p>" in html and "Not reviewed" not in html
    assert {r[0] for r in con.execute("SELECT home FROM shown_picks")} == {"Home0"}


def test_the_real_app_opens_at_once_and_finishes_in_the_background(app, client, con, arsenal, monkeypatch):
    _two(client, con, arsenal)
    app.config["TESTING"] = False
    gate = threading.Event()

    def call(cfg, messages, **k):
        assert gate.wait(20)
        return json.dumps({"games": [{"id": g["id"], **KEEP} for g in json.loads(messages[1]["content"])["games"]]})
    monkeypatch.setattr(llm, "_call", call)
    activity._STATE["last"].clear()
    store.save_settings(con, ai_go="fb")                     # "Get the picks" was pressed
    con.commit()
    t = time.time()
    html = client.get("/quick").get_data(as_text=True)
    assert time.time() - t < 10 and "The AI is looking at 2 more games" in html and '<article class="pick' not in html
    assert 'data-review="/review/status?job=' in html and client.get("/review/status").get_json()["running"]
    gate.set()
    for _ in range(100):
        s = client.get("/review/status").get_json()
        if not s["running"]:
            break
        time.sleep(0.1)
    assert not s["running"] and (s["done"], s["total"]) == (2, 2)
    html = client.get("/quick").get_data(as_text=True)
    assert html.count('<article class="pick') == 2 and 'data-review="' not in html and "Every pick below was decided by the AI" in html


def test_a_review_that_cannot_finish_does_not_start_over_and_over(app, client, con, arsenal, monkeypatch):
    _two(client, con, arsenal)
    app.config["TESTING"] = False
    tries = []

    def call(cfg, messages, **k):
        tries.append(1)
        raise llm.LLMError("the key was refused")
    monkeypatch.setattr(llm, "_call", call)
    nap = time.sleep                                         # the next line switches off every sleep, this test's own too
    monkeypatch.setattr(review.time, "sleep", lambda s: None)
    monkeypatch.setattr(review.complete, "__defaults__", ("pick", False, None, lambda s: None))
    activity._STATE["last"].clear()
    store.save_settings(con, ai_go="fb")
    con.commit()
    client.get("/quick")
    for _ in range(100):
        if not client.get("/review/status").get_json()["running"]:
            break
        nap(0.1)
    n = len(tries)
    html = client.get("/quick").get_data(as_text=True)
    nap(0.5)
    assert len(tries) == n and "the key was refused" in html and "Review them again" in html
