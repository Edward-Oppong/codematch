"""One bet per game by fixed rules, his own choice as an option, leagues by price, and slips that say what they are worth (Eddie, 31 Dec 2026)."""
import json
import re
import time

import pytest

from app import fixtures, store
from app.analysis import choice, league, llm
from app.db import connect
from app.routes import bridge, simple
from app.sources.sportybet import importer
from conftest import FIX, future
from test_calendar import dear

pytestmark = pytest.mark.strong
HERE = {"Origin": "http://localhost"}


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def _games(con, ev, n, hours=30, first=1):
    for i in range(first, first + n):
        importer.import_text(con, json.dumps({"bizCode": 10000, "data": {**future(ev, hours), "eventId": f"sr:match:{i}", "homeTeamName": f"Alpha{i}", "awayTeamName": f"Beta{i}"}}))
    con.commit()


def _odds(html):
    return [float(x) for x in re.findall(r'name="sel"[^>]*data-odds="([\d.]+)"', html)]


def _ai(monkeypatch, con, pick):
    """A stand in for Groq. pick(sheet) -> the option number as it was sent, or None."""
    store.save_settings(con, groq_key="k", groq_on=True)
    seen = []

    def call(cfg, messages, **k):
        games = json.loads(messages[1]["content"])["games"]
        seen.extend(games)
        return json.dumps({"games": [{"id": g["id"], "choice": pick(g), "reason": "It fits the game.", "confidence": "medium"} for g in games]})
    monkeypatch.setattr(llm, "_call", call)
    return seen


# ---- 9 and 14: fixed rules, or his own choice ----
def test_nothing_chosen_means_the_same_rules_for_every_game(client, con, arsenal):
    _games(con, arsenal, 2)
    html = client.get("/quick").get_data(as_text=True)
    probs = [float(x) for x in re.findall(r'name="sel"[^>]*data-prob="([\d.]+)"', html)]
    assert len(_odds(html)) == 2 and min(_odds(html)) >= 1.10 and min(probs) >= .6 and "Using your choice" not in html
    assert "My own choice" in html and '<details id="own">' in html


def test_his_choice_beats_the_rules_and_the_ai_hears_of_it(client, con, arsenal, monkeypatch):
    _games(con, arsenal, 1)
    seen = _ai(monkeypatch, con, lambda g: 1)
    html = client.get("/quick?f=1&lo=3&hi=5&minp=").get_data(as_text=True)
    assert len(_odds(html)) == 1 and 3 <= _odds(html)[0] <= 5 and "Using your choice: odds 3 to 5." in html and '<details id="own" open>' in html
    assert seen[0]["asked_for"].startswith("odds from 3 to 5")
    assert con.execute("SELECT own FROM shown_picks").fetchone()["own"] == 1
    client.get("/quick")
    assert "asked_for" not in seen[-1] and con.execute("SELECT COUNT(*) FROM shown_picks WHERE own=0").fetchone()[0] == 1


# ---- 9: the AI cannot lean on the order ----
@pytest.mark.mixed
def test_the_options_are_mixed_and_the_answer_finds_its_way_back(client, con, arsenal, monkeypatch):
    _games(con, arsenal, 6)
    seen = _ai(monkeypatch, con, lambda g: max(g["options"], key=lambda o: o["odds"])["option"])
    html = client.get("/quick?f=1&minp=30").get_data(as_text=True)
    assert len(seen) == 6 and all([o["option"] for o in g["options"]] == list(range(1, len(g["options"]) + 1)) for g in seen)
    assert len({[o["cost"] for o in g["options"]].index(min(o["cost"] for o in g["options"])) for g in seen}) > 1         # the cheapest is not always the first
    best = {g["id"]: max(o["odds"] for o in g["options"]) for g in seen}
    got = {m[1]: float(m[0]) for m in re.findall(r'data-odds="([\d.]+)"[^>]*data-game="([^"]+)"', html)}
    assert sum(round(got[i], 2) == best[i] for i in got) >= 4                       # the page may take a second choice to stay varied
    row = con.execute("SELECT * FROM llm_log LIMIT 1").fetchone()
    assert row["choice_label"] != row["first_label"]


@pytest.mark.mixed
def test_how_bets_hang_together_is_renumbered_with_them():
    game = {"id": "sr:match:7", "options": [{"label": x, "bet": x} for x in "abcd"], "together": ["Options 1 and 3 can never both win.", "Option 2 is safe whenever option 4 wins."]}
    sent = json.loads(llm.messages([game], "cost", "pick")[1]["content"])["games"][0]
    at = {o["bet"]: o["option"] for o in sent["options"]}
    assert sent["together"] == [f"Options {at['a']} and {at['c']} can never both win.", f"Option {at['b']} is safe whenever option {at['d']} wins."]
    assert llm.read_answer({"choice": at["c"], "second": at["a"], "reason": "x"}, game)["choice"] == 2
    assert [o["bet"] for o in json.loads(llm.messages([game], "cost", "slip")[1]["content"])["games"][0]["options"]] == list("abcd")


def test_an_answer_that_could_not_be_used_does_not_count_as_agreeing(client, con, arsenal, monkeypatch):
    _games(con, arsenal, 1)
    store.save_settings(con, groq_key="k", groq_on=True)
    monkeypatch.setattr(llm, "_call", lambda c, m, **k: json.dumps({"games": [{"id": "sr:match:1", "choice": 2, "reason": "A sure win.", "confidence": "high"}]}))
    client.get("/quick")
    assert con.execute("SELECT task FROM llm_log").fetchone()["task"] == "unused"


# ---- 10: leagues by price ----
def _calendar(con):
    d = json.load(open(f"{FIX}/calendar_today.json", encoding="utf-8"))
    now = int(time.time() * 1000)
    for t in d["data"]["tournaments"]:
        for i, e in enumerate(t["events"]):
            e["estimateStartTime"] = now + (1 + i % 5) * 3600000
    fixtures.save_page(con, d)
    store.put_blob(con, "calendar:sr:sport:1", "meta", {"total": 0, "started": 1})
    con.commit()
    return now


def test_the_league_list_says_what_each_league_costs(client, con):
    now = _calendar(con)
    chips = {f"{c['category']}, {c['name']}": c for c in fixtures.board(con, "sr:sport:1", now)["chips"]}
    assert round(chips["England, Premier League"]["cut"], 1) == 2.0 and chips["England, Premier League"]["price"] == "good"
    assert chips["Thailand, Thai League 1"]["price"] == "fair" and chips["Rwanda, Premier League"]["price"] == "dear"
    html = client.get("/quick?step=2").get_data(as_text=True)
    assert html.index("Good price") < html.index("Expensive") and "keeps 2.0" in html and "Next 3 hours" in html
    assert fixtures.cut({"markets": [{"id": "219", "outcomes": [{"odds": "1.90"}, {"odds": "1.90"}]}]}) == 5.0 and fixtures.cut({"markets": []}) is None


def test_next_three_hours_takes_only_games_of_well_priced_leagues_that_start_soon(client, con):
    now = _calendar(con)
    r = client.post("/bridge/fetch-leagues", data={"sport": "fb", "soon": "1"}, headers=HERE).get_json()
    j = bridge._job(con)
    ids = re.findall(r"eventId=(sr(?::|%3A)match(?::|%3A)\d+)", " ".join(q["url"] for q in j["requests"]))
    rows = fixtures.find(con, [i.replace("%3A", ":") for i in ids])
    cuts = {r_["event_id"]: r_["tournament_id"] for r_ in con.execute("SELECT event_id, tournament_id FROM fixtures")}
    prices = fixtures.prices(con, "sr:sport:1", now)
    assert r["n"] == len(rows) > 0 and all(now < x["start_ms"] <= now + 3 * 3600000 + 5000 and prices[cuts[x["event_id"]]] <= fixtures.GOOD for x in rows)
    assert "soon=" in j["redirect_to"]


def test_the_soon_page_shows_only_those_games_and_ends_by_itself(client, con, arsenal):
    _games(con, arsenal, 1, hours=2)
    _games(con, arsenal, 1, hours=20, first=2)
    t = int(time.time())
    html = client.get(f"/quick?soon={t}").get_data(as_text=True)
    assert len(_odds(html)) == 1 and "Only games that start before" in html and "Alpha1" in html
    assert simple.soon_window(t - 4 * 3600, t * 1000) is None and simple.soon_window("x", t * 1000) is None
    assert len(_odds(client.get(f"/quick?soon={t - 9 * 3600}").get_data(as_text=True))) == 2


def test_the_ai_hears_about_the_league_but_not_about_a_few_lucky_picks(con, arsenal):
    _games(con, arsenal, 1)
    tid = con.execute("SELECT tournament_id FROM events").fetchone()[0]
    con.execute("INSERT INTO fixtures(event_id, sport_id, tournament_id, start_ms, seen_at, cut) VALUES('sr:match:1','sr:sport:1',?,1,1,2.2)", (tid,))
    con.execute("INSERT INTO league_standings(tournament_id, team_name, played_home, gf_home, ga_home) VALUES(?,'A',40,64,48)", (tid,))
    for i in range(20):
        con.execute("INSERT INTO shown_picks(event_id, label, sport) VALUES('sr:match:1', ?, 'fb')", (f"x{i}",))
    con.commit()
    assert league.about(con, "sr:match:1", "sr:sport:1") == {"sportybet_keeps_of_100": 2, "home_teams_score_goals": 1.6, "away_teams_score_goals": 1.2}


# ---- 7 and 11: one list ----
def test_the_old_lists_lead_to_the_picks_and_a_match_keeps_its_page(client, con, arsenal):
    _games(con, arsenal, 1)
    for old, sport in (("/leagues/", "fb"), ("/basketball/", "bb"), ("/games/", "fb"), ("/games/steam", "fb"), ("/basketball/games", "bb"), ("/basketball/steam", "bb")):
        assert client.get(old).headers["Location"].endswith(f"/quick?sport={sport}"), old
    assert client.get("/leagues/?mode=screen").status_code == client.get("/basketball/?mode=screen").status_code == client.get("/games/sr:match:1").status_code == 200
    html = client.get("/quick").get_data(as_text=True)
    assert 'href="/games/sr:match:1"' in html and "</span> Leagues" not in html and "</span> Games" not in html


# ---- 12 and 14: long lists and Markets ----
def test_markets_shows_the_best_of_every_type_until_he_ticks_some(client, con, arsenal):
    html = client.get("/markets").get_data(as_text=True)
    assert "No games fetched for these days yet" in html and "Get the best games" in html and 'id="pick-filters"' not in html                 # no empty second step
    _games(con, arsenal, 30)
    html = client.get("/markets").get_data(as_text=True)
    kinds = re.findall(r"<span>Type of bet</span><b>([^<]+)</b>", html)
    assert len(set(kinds)) >= 6 and max(kinds.count(k) for k in kinds) <= 2 and len(set(re.findall(r'data-game="([^"]+)"', html))) == len(kinds)


def test_the_list_has_pages_of_fifty_and_nothing_is_ticked(client, con, arsenal):
    _games(con, arsenal, 3)
    html = client.get("/quick").get_data(as_text=True)
    form = html.split('id="pick-form"')[1].split("</form>")[0]
    assert 'data-size="50"' in form and "data-tick-all" not in form and " checked" not in form and 'data-best="3"' not in form and 'data-best="5"' not in form and 'data-best="all"' in form and "data-back=" in form


# ---- 13: Parlay Builder ----
def test_three_slips_are_ready_before_anything_is_typed(client, con, arsenal):
    _games(con, arsenal, 10)
    html = client.get("/build").get_data(as_text=True)
    assert all(f"<b>{n}</b>" in html for n in ("Small", "Middle", "Big")) and html.count(" come back on average") == 3 and "The AI approved every pick in them" in html
    assert "Each pick wins at least" in html.split('id="own"')[1]


def test_a_pick_can_be_swapped_and_a_long_shot_is_named(client, con, arsenal):
    _games(con, arsenal, 25)
    html = client.get("/build?odds=5").get_data(as_text=True)
    games = re.findall(r'data-game="([^"]+)"', html)
    assert min(_odds(html)) >= 1.05 and html.count("Swap this pick") == len(games) and 'id="long-shot"' not in html
    again = client.get(f"/build?odds=5&skip={games[0]}").get_data(as_text=True)
    assert games[0] not in re.findall(r'data-game="([^"]+)"', again) and "You swapped out 1 game" in again
    assert "total odds of 5 win" in client.get("/build?odds=60").get_data(as_text=True)


def test_a_game_the_ai_left_out_is_not_used_in_a_slip(client, con, arsenal, monkeypatch):
    from app.analysis import review
    _games(con, arsenal, 6)
    monkeypatch.setattr(review, "passed", lambda c, ids, mode, slot: {"sr:match:1", "sr:match:2"} if slot == simple.slot_of(choice.parse({}, None)) else set())
    html = client.get("/build?odds=3").get_data(as_text=True)
    assert not {"sr:match:1", "sr:match:2"} & set(re.findall(r'data-game="([^"]+)"', html)) and "2 games are not used, because the AI left them out" in html


def test_what_the_ai_left_out_is_found_again(con, arsenal):
    from app.analysis import review
    store.save_settings(con, groq_key="k", groq_on=True)
    g = {"id": "sr:match:3", "slot": "s", "options": [{"label": "a", "odds": 1.5, "cost": 2}]}
    llm._ensure(con)
    review._keep(con, [g], {"sr:match:3": {"choice": None, "reason": "x", "confidence": "high"}}, "cost", "pick")
    assert review.passed(con, ["sr:match:3", "sr:match:4"], "cost", "s") == {"sr:match:3"} and not review.passed(con, ["sr:match:3"], "cost", "other")


# ---- 1: progress in one place ----
def test_how_far_a_fetch_is_stands_in_activity_only(client):
    html = client.get("/quick").get_data(as_text=True)
    assert "Follow it in Activity" in html and "Fetching: ${" not in html
