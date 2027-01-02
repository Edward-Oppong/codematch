"""The system finds the games by itself, and the strong pick rules on Value Singles."""
import json
import re
import time

import pytest

from app import store
from app.analysis import choice, price, ranking, today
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


def put(con, ev, full=True):
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": ev}))
    if not full:
        con.execute("UPDATE events SET full_at=NULL")
        con.commit()


def found(con, sport="fb", **k):
    now = int(time.time() * 1000)
    return today.games_with_candidates(con, sport, now, now + 5 * DAY, **k)


def test_one_click_brings_odds_and_stats_and_asks_nothing(client, con, arsenal):
    """Eddie, 28 Dec 2026: the user does not know how to bet, so the system finds the games. He ticks picks only for his code."""
    ev = future(arsenal, 30)
    calendar(con, listed(ev, 1), listed(ev, 2), listed(ev, 3))
    r, k = fetch(client, ["sr:tournament:17"], ev["estimateStartTime"]).get_json(), bridge.key(con)
    assert len(client.get(f"/bridge/job?v=9&k={k}&srt={TOK}", headers=SB).get_json()["requests"]) == 3
    send = lambda obj: [q["url"].split("/gismo/")[1] for q in client.post(f"/bridge/import?job={r['id']}&k={k}", data=json.dumps(obj), headers=SB).get_json()["add"]]
    asked = [u for e in (game(ev, 1), game(dear(ev), 2), game(ev, 3)) for u in send({"bizCode": 10000, "data": e})]
    assert asked == ["match_info/1", "match_info/3"]                       # no stats for the game that costs too much
    assert "stats_team_lastx/42" in send(info(1, 42, 34, leaguetable=True, headtohead=True))
    client.post(f"/bridge/done?job={r['id']}&k={k}&failed=0", headers=SB)
    s = client.get(f"/bridge/status?job={r['id']}").get_json()
    assert s["status"] == "done" and "Stats asked for the 2 best priced" in s["summary"] and s["redirect_to"]      # none came: on to the picks anyway
    html = page(client, "?sport=fb&step=3")
    assert 'type="checkbox" name="eid"' not in html and cards(html) >= 1


def test_a_game_only_a_chosen_market_can_use_gets_the_deciding_stats_only(con, arsenal):
    add = [{"url": f"{bridge.GISMO_BASE}/{u}"} for u in ("stats_team_lastx/42", "stats_season_topgoals/1")]
    for cost, n in ((2.0, 2), (4.0, 1)):
        price.save_fair(con, "1", {"cost": cost})
        assert len(bridge._worth_asking(con, 1, add)) == n
    assert len(bridge._worth_asking(con, 99, add)) == 2                    # a game asked for on its own


def test_no_stats_no_wait_and_the_cheapest_bet_comes_first(client, con, arsenal):
    put(con, future(arsenal, 30))
    g, bets = found(con)[0]
    assert [c["cost"] for c in bets] == sorted(c["cost"] for c in bets) and bets[0]["cost"] == pytest.approx(100 * (1 - bets[0]["odds"] * bets[0]["prob"] - bets[0]["push"]))
    html = page(client, "?sport=fb&step=3")
    assert cards(html) == 1 and "1 game checked, 1 with a good bet." in html and "odds only, no team stats" in html and " per 100" in html
    assert "Stake" not in html.split("<main")[1].split("</main")[0] and "still wait" not in html


def test_a_game_with_only_dear_bets_is_not_a_good_game(client, con, arsenal):
    """Eddie, 30 Dec 2026: only good games, however few. Before, a dear one was shown so that the page was never empty."""
    put(con, dear(future(arsenal, 30)))
    html = page(client, "?sport=fb&step=3")
    assert cards(html) == 0 and "None wins at least 8 times in 10 at odds of 1.10 or more" in html


def test_a_short_list_of_markets_gives_no_pick(client, con, arsenal):
    put(con, future(arsenal, 30), full=False)
    assert cards(page(client, "?sport=fb&step=3&f=1&minp=30")) == 0


def test_stats_never_move_a_chance_or_remove_a_bet(con, arsenal):
    put(con, future(arsenal, 30))
    before = [(c["label"], c["adjusted"]) for c in found(con)[0][1]]
    _seed_sportradar_stats(con)
    g, bets = found(con)[0]
    assert [(c["label"], c["adjusted"]) for c in bets] == before and g["stats"] == "found" and bets[0]["basis"] == "prices and stats"


def test_the_ai_chooses_among_different_bets_close_to_the_cheapest(con, arsenal):
    put(con, future(arsenal, 30))
    f = choice.parse({}, None)
    (g, bets), = choice.plan(found(con, families=choice.FAMILIES["fb"]), "cost", f)[0]
    assert 2 <= len(bets) <= ranking.K and bets[0]["cost"] == min(b["cost"] for b in bets) and max(b["cost"] for b in bets) <= bets[0]["cost"] + ranking.CLOSE + 1e-6
    same = [ranking._bet(b["label"], b) for b in bets]
    assert len({(m, b["family"]) for m, b in zip(same, bets)}) == len(bets)


def test_every_good_game_is_on_the_page_the_likeliest_first(client, con, arsenal):
    ev = future(arsenal, 30)
    for i in range(1, 24):
        put(con, {**(dear(ev) if i < 6 else ev), "eventId": f"sr:match:{i}", "homeTeamName": f"H{i}", "awayTeamName": f"A{i}"})
    own = page(client, "?sport=fb&step=3&f=1&minp=30")
    assert cards(own) == 23 and own.count("<b>Expensive:</b>") == 5                     # his own choice hides nothing, but says it
    html = page(client, "?sport=fb&step=3")
    costs = [float(x) for x in re.findall(r"cost ([\d.]+) per 100", html)]
    chances = [float(x) for x in re.findall(r'data-prob="([\d.]+)"', html)]
    assert cards(html) == 18 and chances == sorted(chances, reverse=True) and max(costs) <= 7
    assert min(chances) >= .8 and "23 games checked, 18 with a good bet" in html
    assert "Show more" not in html


def test_basketball_goes_by_the_same_rules(client, con):
    from test_calendar import nba
    put(con, nba())
    bets = found(con, "bb", families=["lines", "totals", "halves", "quarters"])[0][1]
    assert bets and bets[0]["cost"] <= 3 and "Memphis" in page(client, "?sport=bb&step=3")


def test_team_stats_can_be_asked_for_the_shown_picks(client, con, arsenal):
    put(con, future(arsenal, 30))
    html = page(client, "?sport=fb&step=3")
    assert "Get their team stats" in html and f'type="hidden" name="eid" value="{EID}"' in html
    r = client.post("/bridge/stats-games", data={"eid": EID}, headers=HERE).get_json()
    assert r["id"] and "/stats_match_stats/" in bridge._job(con)["requests"][0]["url"]
    store.put_blob(con, f"sr_match:{MID}", "meta", {"covers": {"leaguetable": False, "headtohead": False}})
    con.commit()
    assert "Get their team stats" not in page(client, "?sport=fb&step=3")                      # known to have none: asking again would never help


# ---------- the Markets page ----------
def markets(client, q=""):
    return client.get("/markets" + q).get_data(as_text=True)


def test_every_market_sportybet_offers_can_be_ticked(client, con, arsenal):
    ev = future(arsenal, 30)
    put(con, ev)
    html = markets(client)
    ids = {m["id"] for m in ev["markets"] if any(o["isActive"] == 1 and 0 < float(o["probability"]) < 1 for o in m["outcomes"])}
    assert html.count('name="mids"') == len(ids) > 300 and "Player shots" in html and "Anytime Goalscorer" in html and "The best bet of every type" in html and cards(html) == 1


def test_a_player_market_gives_a_pick_that_can_go_into_a_code(client, con, arsenal):
    put(con, future(arsenal, 30))
    html = markets(client, "?f=1&mids=40")
    assert cards(html) == 1 and "Anytime Goalscorer: Gyokeres, Viktor" in html and "6.2" in html
    sel = json.loads(html.split("name=\"sel\" value='")[1].split("'")[0].replace("&#34;", '"'))
    p = store.find_picks(con, [sel])[0]
    assert p["raw"] and p["odds"] == 2.4 and client.post("/weigh", data={"sel": json.dumps(sel)}).get_json()["kept"] == 1
    assert "Nothing ticked" in markets(client)                              # the ticks are not remembered
    assert "Anytime Goalscorer: " not in page(client, "?sport=fb&step=3")   # and do not leak into Value Singles


def test_a_worse_paid_name_is_swapped_for_the_same_bet_at_better_odds(client, con, arsenal):
    put(con, future(arsenal, 30))
    sel = {"eventId": EID, "marketId": "548", "specifier": "", "outcomeId": store.load_picks(con, [EID], ["goals"])[EID]["Multigoals: 3-4"]["oid"]}
    b = ranking.better_copy(con, sel)
    assert (b["label"], b["odds"], b["was"]) == ("Goal Bounds: 3-4", 2.4, 1.83)
    assert ranking.better_copy(con, b["sel"]) is None
    html = markets(client, "?f=1&mids=548")
    assert cards(html) == 1 and "Same bet, better odds" in html


def test_a_checked_code_takes_the_better_paid_copy(client, con, arsenal):
    from conftest import make_code
    ev = future(arsenal, 30)
    put(con, ev)
    oid = store.load_picks(con, [EID], ["goals"])[EID]["Multigoals: 3-4"]["oid"]
    importer.import_text(con, json.dumps(make_code("TWIN01", ev, [("548", "", oid)])))
    html = client.get("/check/TWIN01").get_data(as_text=True)
    assert "Same bet, better odds" in html and "at 2.40 instead of 1.83" in html and "450001" in html


def test_a_refund_counts_in_the_cost_of_a_market(con, arsenal):
    ev = future(arsenal, 30)
    put(con, ev)
    cost = {r["name"]: r["cost"] for r in con.execute("SELECT name, cost FROM market_kinds")}
    known = min(100 * (1 - v["ret"]) for k, v in store.load_picks(con, [EID], ["goals"])[EID].items() if k.startswith("Draw No Bet") and v["odds"] >= 1.2)
    assert cost["Draw No Bet"] == pytest.approx(known) and "Asian Handicap" in cost and "Handicap" not in cost


def test_games_from_an_older_version_list_their_markets_too(client, con, arsenal):
    put(con, future(arsenal, 30))
    con.execute("DELETE FROM market_kinds")
    con.commit()
    assert markets(client).count('name="mids"') > 300
