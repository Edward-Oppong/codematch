"""Odds first: SportyBet's odds are the guide, stats are optional, and the filters get the highest chance there is."""
import itertools
import json
import re
import time

import pytest

from app.analysis import choice, today
from app.db import connect
from conftest import future, upload
from werkzeug.datastructures import MultiDict


@pytest.fixture
def con(client, app, arsenal):
    for i in range(3):
        ev = future(arsenal, 5 + i)
        ev.update(eventId=f"sr:match:80{i}", homeTeamName=f"Home{i}", awayTeamName=f"Away{i}")
        upload(client, json.dumps({"bizCode": 10000, "data": ev}))
    return connect(app.config["DB_PATH"])


def _games(con):
    now = int(time.time() * 1000)
    return today.games_with_candidates(con, "fb", now, now + 3 * 86400000, families=choice.FAMILIES["fb"])


def _f(**k):
    return choice.parse(MultiDict({"f": "1", **k}), None, "fb")


def test_picks_need_no_stats(client, con):
    html = client.get("/quick").get_data(as_text=True)
    assert html.count('<article class="pick') == 3 and "Highest chance inside your filters (3)" in html
    assert "Add team stats (optional)" in html and "waiting for stats" not in html.lower()


@pytest.mark.parametrize("k", [{}, {"lo": "1.5"}, {"zone": "medium"}, {"zone": "high"}, {"fam": "btts"}, {"dir": "over", "lo": "1.4"}])
def test_the_pick_has_the_highest_chance_the_filters_allow(con, k):
    for _, cands in _games(con):
        f = _f(**k)
        inside = choice.within(cands, f)
        best = max(choice._chance(c) for c in inside)
        first = choice.options(cands, "safe", f)[0]
        assert choice.fits(first, f) and choice._chance(first) >= best - 0.02 - 1e-9      # within 2 points, where the cheaper one goes first
        assert all(choice._chance(c) >= best - 0.05 - 1e-9 for c in choice.options(cands, "safe", f))


def test_higher_odds_in_the_filter_cost_chance(con):
    [(_, cands), *_] = _games(con)
    at = [choice._chance(choice.options(cands, "safe", _f(lo=lo))[0]) for lo in ("1.2", "1.5", "2", "3")]
    assert at == sorted(at, reverse=True) and at[0] > 0.75 > at[2]


def test_total_odds_use_every_option_to_find_the_highest_chance(con):
    games, f = _games(con), _f(goal="3", lo="1.2", hi="5")
    plan, _ = choice.plan(games, "safe", f)
    firsts = [o[0] for _, o in plan]
    best = 0
    for r in range(1, len(firsts) + 1):
        for combo in itertools.combinations(firsts, r):
            odds = chance = 1
            for c in combo:
                odds *= c["odds"]; chance *= c["prob"]
            if odds >= 3 - 1e-9:
                best = max(best, chance)
    pools = [sorted(choice.within(c, f), key=lambda x: -x["prob"])[:] for _, c in games]
    brute = max((a["prob"] * b["prob"] for a in pools[0] for b in pools[1] if a["odds"] * b["odds"] >= 3), default=0)
    brute = max([brute] + [a["prob"] for a in pools[0] if a["odds"] >= 3])
    assert best >= brute - 0.01                                    # as good as the best one or two game set


def test_the_page_reaches_the_total_odds(client, con):
    html = client.get("/quick?f=1&goal=4").get_data(as_text=True)
    got = re.search(r"(\d) picks? ticked for total odds of (\d+\.\d+)", html)
    assert got and 4 <= float(got.group(2)) < 4.6


def test_expensive_picks_only_when_nothing_cheaper_fits_and_they_say_so(client, con):
    games = _games(con)
    assert any(c.get("costly") for _, cs in games for c in cs)
    assert not any(c.get("costly") for _, cs in games for c in choice.options(cs, "safe", _f()))
    html = client.get("/quick?f=1&fam=corners&lo=1.4&hi=2.2").get_data(as_text=True)
    assert html.count('<article class="pick') == 3 and "Expensive: about" in html
    assert "% of bankroll" not in html and "Worth a stake (" not in html


def test_no_stake_is_ever_suggested_from_odds_alone(client, con):
    for mode in ("safe", "value", "pays"):
        html = client.get(f"/quick?mode={mode}").get_data(as_text=True)
        assert "% of bankroll" not in html and "Worth a stake (" not in html, mode


def test_total_odds_are_not_called_out_of_reach_while_reviews_run(app, client, con, monkeypatch):
    """Two of three games decided, the third still with the supervisors."""
    from app import store
    from app.analysis import llm, review
    from app.routes import activity
    store.save_settings(con, groq_key="k", groq_on=True, groq_research=False)
    app.config["TESTING"] = False
    monkeypatch.setattr(activity, "request_review", lambda *a, **k: True)
    monkeypatch.setattr(review, "saved", lambda c, facts, mode, task="pick": {facts[0]["id"]: {"choice": 0, "reason": "ok", "confidence": "medium"}})
    html = client.get("/quick?f=1&goal=50").get_data(as_text=True)
    assert "are chosen when the reviews are done" in html and "can't reach total odds" not in html
