"""The free limits are spent on decisions, not on asking the same thing again (Eddie, 29 Dec 2026)."""
import io
import json
import time
import urllib.error

import pytest

from app import store
from app.analysis import council, llm, review
from app.db import connect


@pytest.fixture
def con(app):
    c = connect(app.config["DB_PATH"])
    store.save_settings(c, groq_key="k", groq_on=True, or_key="k", or_models="a/one:free,b/two:free")
    return c


def sheet(i, odds=1.40, cost=1.0, stats=False, **more):
    return {"id": f"sr:match:{i}", "match": f"A{i} v B{i}", "stats": {"found": stats}, "odds_say": {"home_win_pct": 70},
            "options": [{"label": "1X2: Home", "bet": "A to win", "odds": odds, "chance_pct": 70, "cost": cost, **more},
                        {"label": "Total: Under 4", "bet": "Fewer than 4", "odds": 1.30, "chance_pct": 74, "cost": 1.5}]}


class Ai:
    def __init__(self, monkeypatch, reason="Few goals are likely.", choice=2):
        self.groq, self.other, self.reason, self.choice, self.fail = [], [], reason, choice, None
        monkeypatch.setattr(llm, "_call", self.one)
        monkeypatch.setattr(council, "_call", self.two)

    def answer(self, m):
        return json.dumps({"games": [{"id": g["id"], "choice": self.choice, "reason": self.reason, "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]})

    def one(self, cfg, m, **k):
        if self.fail:
            raise self.fail
        self.groq.append(len(json.loads(m[1]["content"])["games"]))
        return self.answer(m)

    def two(self, cfg, model, m):
        self.other.append(model)
        return self.answer(m)


def test_a_wrong_number_costs_one_request_and_keeps_the_choice(con, monkeypatch):
    ai = Ai(monkeypatch, reason="They average 77.77 goals.")
    v, note = review.complete(con, [sheet(1), sheet(2)], "cost")
    assert ai.groq == [2] and not ai.other and note is None
    assert v["sr:match:1"]["choice"] == 1 and "77" not in v["sr:match:1"]["reason"] and v["sr:match:1"]["confidence"] == "low"


def test_news_or_a_promise_falls_back_to_the_systems_pick_at_once(con, monkeypatch):
    for i, why in enumerate(("Their striker is injured.", "A guaranteed win."), 1):
        ai = Ai(monkeypatch, reason=why)
        v = review.complete(con, [sheet(i)], "cost")[0][f"sr:match:{i}"]
        assert ai.groq == [1] and v["choice"] == 0 and "own pick stays" in v["reason"]


def test_a_refused_answer_about_a_slip_approves_nothing_and_is_not_asked_twice(con, monkeypatch):
    ai = Ai(monkeypatch, reason="They average 77.77 goals.", choice=1)
    for _ in range(3):
        assert llm.judge(con, [sheet(1)], "cost", "slip")[0] == {}
    assert ai.groq == [1]


def test_a_short_rest_is_waited_for_and_the_stand_in_is_left_alone(con, monkeypatch):
    ai, slept = Ai(monkeypatch), []
    ai.fail = llm.LLMError("Groq's free limit is used up for now", wait=40)

    def rest(s):
        slept.append(s)
        ai.fail = None
        store.save_settings(con, groq_pause_until=0)
    v, note = review.complete(con, [sheet(i) for i in range(5)], "cost", wait=True, sleep=rest)
    assert len(v) == 5 and len(slept) == 1 and not ai.other and ai.groq == [3, 2]


def test_a_used_up_day_goes_to_the_stand_in_once(con, monkeypatch):
    ai = Ai(monkeypatch)
    ai.fail = llm.LLMError("Groq's free limit is used up for now", wait=5000)
    v, note = review.complete(con, [sheet(i) for i in range(5)], "cost", wait=True, sleep=lambda s: 1 / 0)
    assert len(v) == 5 and ai.other == ["a/one:free"] and v["sr:match:0"]["by"] == "one"


def test_a_stand_in_that_never_gives_a_usable_answer_rests_until_tomorrow(con, monkeypatch):
    ai = Ai(monkeypatch)
    monkeypatch.setattr(council, "_call", lambda cfg, model, m: ai.other.append(model) or "I like the over.")
    for i in range(6):
        why = []
        council.alone(con, [sheet(i)], "cost", why=why)
    assert len(ai.other) == 2 * council.GIVE_UP and "until tomorrow" in why[0] and council.used_today(con) == 2 * council.GIVE_UP
    monkeypatch.setattr(council, "_call", lambda cfg, model, m: '{"ok": true}')
    assert council.test_connection(con)[0] and not council._useless(con, "a/one:free")


def test_a_small_move_of_the_odds_keeps_the_decision_and_a_big_one_does_not(con, monkeypatch):
    ai = Ai(monkeypatch, choice=1)
    review.complete(con, [sheet(1)], "cost")
    assert review.saved(con, [sheet(1, odds=1.43)], "cost")["sr:match:1"]["choice"] == 0
    swapped = sheet(1, odds=1.43)
    swapped["options"].reverse()                                                    # the list came in another order: the same bet, not the same number
    assert review.saved(con, [swapped], "cost")["sr:match:1"]["choice"] == 1
    for other in (sheet(1, odds=1.55), sheet(1, stats=True), sheet(1, odds=1.41, outside_pays_pct=-6.0)):
        assert review.saved(con, [other], "cost") == {}
    assert ai.groq == [1]


def test_an_old_reason_never_quotes_old_numbers(con, monkeypatch):
    Ai(monkeypatch, reason="It wins 70 times in 100.", choice=1)
    review.complete(con, [sheet(1)], "cost")
    new = sheet(1, odds=1.41)
    new["odds_say"] = {"home_win_pct": 68}
    new["options"][0]["chance_pct"] = 68
    assert review.saved(con, [new], "cost")["sr:match:1"]["reason"] == review.MOVED


def test_a_broken_json_answer_is_still_read(con, monkeypatch):
    body = json.dumps({"error": {"code": "json_validate_failed", "failed_generation": 'Here: {"games": [{"id": "sr:match:1", "choice": 1, "reason": "Fine.", "confidence": "medium"}]}'}})
    asked = []

    def op(req, timeout=0):
        asked.append(1)
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(body.encode()))
    monkeypatch.setattr(llm.urllib.request, "urlopen", op)
    assert review.complete(con, [sheet(1)], "cost")[0]["sr:match:1"]["choice"] == 0 and len(asked) == 1


def test_a_game_it_skipped_is_asked_once_more_and_not_for_ever(con, monkeypatch):
    ai = Ai(monkeypatch)
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **k: ai.groq.append(1) or json.dumps({"games": [{"id": "sr:match:1", "choice": 1, "reason": "Fine.", "confidence": "medium"}]}))
    monkeypatch.setattr(council, "_call", lambda *a: ai.other.append(1) or '{"games": []}')
    v, note = review.complete(con, [sheet(1), sheet(2)], "cost", wait=True, sleep=lambda s: None)
    assert set(v) == {"sr:match:1"} and len(ai.groq) <= 3 and len(ai.other) <= 2 and note


def test_only_the_unfinished_page_is_taken_up_again(client, app, con, monkeypatch):
    from app.routes import activity
    done = []
    monkeypatch.setattr(activity, "warm", lambda db, sport, *a, **k: done.append(sport))
    store.save_settings(con, groq_retry_pending=True, review_left={"sport": "bb", "mode": "cost", "start": 1, "end": 2, "f": {}})
    client.get("/activity")
    client.get("/activity")
    assert done == ["bb"]


def test_settings_show_what_was_spent_and_what_it_decided(client, con, monkeypatch):
    Ai(monkeypatch)
    review.complete(con, [sheet(1), sheet(2)], "cost")
    llm.tally(con, "groq", 4000)
    html = client.get("/import/").get_data(as_text=True)
    assert "Groq 2 requests, 4,000 tokens, 2 games decided" in html
