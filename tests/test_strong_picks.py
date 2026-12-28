"""The system finds the games by itself, and the strong pick rules on Value Singles."""
import json
import time

import pytest

from app import store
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


def put(con, ev, fair=True):
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": ev}))
    if fair:
        price.save_fair(con, ev["eventId"].split(":")[-1], price.cheapest(ev))


@pytest.fixture
def stats_in(monkeypatch):
    """Every game has its stats."""
    monkeypatch.setattr(today, "stats_state", lambda con, g: ("found", "stats saved"))


def test_one_click_brings_odds_and_stats_and_asks_nothing(client, con, arsenal):
    """Eddie, 28 Dec 2026: the user does not know how to bet, so the system finds the games. He ticks picks only for his code."""
    ev = future(arsenal, 30)
    calendar(con, listed(ev, 1), listed(ev, 2), listed(ev, 3))
    r, k = fetch(client, ["sr:tournament:17"], ev["estimateStartTime"]).get_json(), bridge.key(con)
    assert len(client.get(f"/bridge/job?v=9&k={k}&srt={TOK}", headers=SB).get_json()["requests"]) == 3
    send = lambda obj: [q["url"].split("/gismo/")[1] for q in client.post(f"/bridge/import?job={r['id']}&k={k}", data=json.dumps(obj), headers=SB).get_json()["add"]]
    asked = [u for e in (game(ev, 1), game(dear(ev), 2), game(ev, 3)) for u in send({"bizCode": 10000, "data": e})]
    assert asked == ["match_info/1", "match_info/3"]                       # nothing for the game that costs too much
    assert "stats_team_lastx/42" in send(info(1, 42, 34, leaguetable=True, headtohead=True))
    client.post(f"/bridge/done?job={r['id']}&k={k}&failed=0", headers=SB)
    s = client.get(f"/bridge/status?job={r['id']}").get_json()
    assert s["status"] == "done" and "2 have a fair price, 1 costs too much" in s["summary"]
    html = page(client, "?sport=fb&step=3")
    assert "Choose your games" not in html and "Don't ask me" not in html and 'type="checkbox" name="eid"' not in html


def test_a_game_only_a_chosen_market_can_use_gets_the_deciding_stats_only(con, arsenal):
    add = [{"url": f"{bridge.GISMO_BASE}/{u}"} for u in ("stats_team_lastx/42", "stats_season_topgoals/1")]
    for cost, n in ((2.0, 2), (4.0, 1)):
        price.save_fair(con, "1", {"cost": cost})
        assert len(bridge._worth_asking(con, 1, add)) == n
    assert len(bridge._worth_asking(con, 99, add)) == 2                    # a game asked for on its own


def test_only_fair_and_complete_games_give_picks(client, con, arsenal, stats_in):
    ev = future(arsenal, 30)
    put(con, ev, fair=False)
    assert cards(page(client, "?sport=fb&step=3")) == 0
    put(con, ev)
    html = page(client, "?sport=fb&step=3")
    assert cards(html) == 1 and "1 game checked, 1 strong pick." in html
    con.execute("UPDATE events SET full_at=NULL")
    con.commit()
    assert cards(page(client, "?sport=fb&step=3")) == 0                    # only the short list: no pick


def test_a_game_too_dear_for_the_system_is_counted_but_never_shown(client, con, arsenal, stats_in):
    put(con, future(arsenal, 30))
    price.save_fair(con, MID, {"cost": 4.6})
    html = page(client, "?sport=fb&step=3")
    assert cards(html) == 0 and "1 game checked, 0 strong picks." in html and "Get the missing stats" not in html


def test_missing_stats_are_one_button_and_no_stats_is_said(client, con, arsenal):
    put(con, future(arsenal, 30))
    html = page(client, "?sport=fb&step=3")
    assert cards(html) == 0 and "1 game with a fair price still needs stats" in html and f'type="hidden" name="eid" value="{EID}"' in html
    r = client.post("/bridge/stats-games", data={"eid": EID}, headers=HERE).get_json()
    assert r["id"] and "/stats_match_stats/" in bridge._job(con)["requests"][0]["url"]
    store.put_blob(con, f"sr_none:{MID}", "meta", {"ts": 1})
    con.commit()
    html = page(client, "?sport=fb&step=3")
    assert "1 game left out: Sportradar has no stats for it." in html and "Get the missing stats" not in html and cards(html) == 0
    con.execute("DELETE FROM blobs WHERE key LIKE 'sr_%'")
    store.put_blob(con, f"sr_match:{MID}", "meta", {"covers": {"leaguetable": False, "headtohead": False}})
    con.commit()
    html = page(client, "?sport=fb&step=3")                                 # known, but nothing covered: asking again would never help
    assert "1 game left out" in html and "Get the missing stats" not in html and "None of these games has stats" in html
    con.execute("DELETE FROM blobs WHERE key LIKE 'sr_%'")
    _seed_sportradar_stats(con)
    assert "still needs stats" not in page(client, "?sport=fb&step=3")


def test_a_game_the_ai_looks_up_is_no_pick_until_it_finds_something(client, con, arsenal):
    put(con, future(arsenal, 30))
    store.put_blob(con, f"ai_ok:{MID}", "meta", {"ts": 1})
    con.commit()
    now = int(time.time() * 1000)
    assert today.games_with_candidates(con, "fb", now, now + 5 * DAY, families=["goals"])[0][0]["ai_only"]
    assert cards(page(client, "?sport=fb&step=3")) == 0


def test_the_limit_is_3_and_5_when_you_choose_the_market(con, arsenal, stats_in):
    put(con, future(arsenal, 30))
    now = int(time.time() * 1000)
    costs = lambda m: [c["cost"] for _, cs in today.games_with_candidates(con, "fb", now, now + 5 * DAY, families=["goals", "corners"], max_cost=m) for c in cs]
    three, five = costs(3.0), costs(5.0)
    assert three and max(three) <= 3 and max(five) > 3 and max(five) <= 5 and len(five) > len(three)
    assert price.limit({"fam": ""}) == 3 and price.limit({"fam": "corners"}) == 5 and price.limit(None) == 3


def test_stats_that_point_against_a_pick_take_it_out(con, arsenal, monkeypatch, stats_in):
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


def test_basketball_goes_by_the_same_rules(client, con, stats_in):
    from test_calendar import nba
    put(con, nba())
    now = int(time.time() * 1000)
    games = today.games_with_candidates(con, "bb", now, now + 5 * DAY, families=["lines", "totals", "halves", "quarters"])
    assert games[0][1] and all(c["cost"] <= 3 for c in games[0][1])
    assert "Memphis" in page(client, "?sport=bb&step=3")
