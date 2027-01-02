"""Every bet counts (Eddie, 29 Dec 2026): each type puts forward its best bet, chance leads, cost is a limit, the page stays varied, and every type is settled."""
import json
import re
import time

import pytest

from app import store
from app.analysis import bet_types, choice, llm, ranking, record
from app.db import connect
from app.routes import simple
from app.sources.sportybet import importer
from conftest import future
from test_strong_picks import game

pytestmark = pytest.mark.strong


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def _put(con, ev, *ids):
    for i in ids:
        importer.import_text(con, json.dumps({"bizCode": 10000, "data": {**game(ev, i), "homeTeamName": f"H{i}", "awayTeamName": f"A{i}"}}))


def _find(con, sport="fb", **f):
    now = int(time.time() * 1000)
    return simple.find(con, sport, now, now + 5 * 86400000, {**choice.parse({}, None, sport), **f})


@pytest.mark.parametrize("bb,name,group,want", [
    (False, "1X2", "Main", "result"), (False, "Over/Under", "Main", "goals"), (False, "Asian Handicap", "Main", "result"), (False, "GG/NG", "Main", "goals"),
    (False, "Home O/U", "Goals", "team_goals"), (False, "1st Half - Over/Under", "Half", "halves"), (False, "2nd Half - Total", "Goals", "halves"),
    (False, "Any Team To Score 2 or More Goals in a Row", "Main", "goals"), (False, "Home Team Or Over X.5", "Combo", "combos"), (False, "1st Half - 1X2 & Total", "Half", "combos"),
    (False, "Team Assists", "Teams", "team_stats"), (False, "Team 2nd half shots on target", None, "team_stats"), (False, "Player to be carded", "Bookings", "players"),
    (False, "Total Goals from 1 to X min", "Minutes", "timing"), (False, "Corner Range", "Corners", "corners"), (False, "Bookings 1X2", "Bookings", "cards"),
    (True, "Winner (incl. overtime)", "Main", "result"), (True, "Over/Under (incl. overtime)", "Main", "points"), (True, "Handicap (incl. overtime)", "Main", "result"),
    (True, "Home Over/Under (incl. overtime)", "Points", "team_points"), (True, "xth quarter - total", "Quarters", "quarters"), (True, "Player points", "Players", "players"),
    (True, "Rebounds O/U (incl. Overtime)", "Stats", "team_stats")])
def test_every_market_has_a_type(bb, name, group, want):
    assert bet_types.kind(bb, name, group) == want


def test_players_team_stats_and_combos_count(con, arsenal):
    _put(con, future(arsenal, 30), 1)
    (_, cands), = _find(con)
    types = {c["type"] for c in cands}
    assert {"result", "goals", "team_goals", "halves", "corners", "cards", "team_stats", "combos", "players"} <= types
    plan, _ = ranking.plan(_find(con), "cost", choice.parse({}, None, "fb"))
    opts = plan[0][1]
    assert len({c["type"] for c in opts}) == len(opts) and all(c["prob"] >= 0.6 and c["cost"] <= bet_types.CEILING for c in opts)
    assert not any("Odd/Even" in c["label"] for c in cands)


def test_a_bet_of_any_type_can_go_into_a_code(client, con, arsenal):
    _put(con, future(arsenal, 30), 1)
    (_, cands), = _find(con)
    for t in ("players", "team_stats", "combos"):
        c = min((c for c in cands if c["type"] == t), key=lambda c: c["cost"])
        assert store.find_picks(con, [c["sel"]])[0]["odds"] == c["odds"], t


def test_the_page_starts_at_eight_in_ten_and_leads_with_the_chance(client, con, arsenal):
    _put(con, future(arsenal, 30), 1)
    html = client.get("/quick").get_data(as_text=True)
    assert "wins at least 8 times in 10, a blend of bets that win over 90% (odds from 1.05) and bets that win 80 to 90% (odds from 1.10), costs at most 7 per 100" in html and html.index("<span>Chance</span>") < html.index("<span>Odds</span>")
    assert float(re.search(r'data-prob="([\d.]+)"', html).group(1)) >= 0.6


def test_the_page_is_varied_without_the_ai(client, con, arsenal):
    _put(con, future(arsenal, 30), *range(1, 21))                        # twenty times the same game: cheapest first gave one bet twenty times
    html = client.get("/quick").get_data(as_text=True)
    kinds = re.findall(r"<span>Type of bet</span><b>([^<]+)</b>", html)
    assert len(kinds) == 20 and len(set(kinds)) >= 3 and max(kinds.count(k) for k in set(kinds)) <= 10


def test_spread_uses_the_second_bet_only_when_a_type_is_full():
    a, b = {"type": "goals", "label": "a"}, {"type": "result", "label": "b"}
    out = bet_types.spread([(a, [b])] * 8, 8)
    assert [c["type"] for c in out[:4]] == ["goals", "goals", "result", "result"] and out[2]["second"] and [c["type"] for c in out].count("goals") == 4
    assert all(c is a for c in bet_types.spread([(a, [b])] * 5, 5)) and all(c is a for c in bet_types.spread([(a, [])] * 8, 8))


SHEET = {"match": "H v A", "odds_say": {"home_win_pct": 69}, "stats": {"found": True, "home": {"corners_per_game": 7.4}},
         "options": [{"bet": "Fewer than 4 goals", "odds": 1.2, "chance_pct": 69.7, "cost": 0.9, "type": "Goals"},
                     {"bet": "H 5 or more corners", "odds": 1.26, "chance_pct": 76.6, "cost": 3.5, "type": "Corners"},
                     {"bet": "H to win", "odds": 1.43, "chance_pct": 69.0, "cost": 1.3, "type": "Who wins"}]}


def test_a_dearer_bet_needs_a_fact_from_the_sheet():
    say = lambda choice, reason: llm._trust_rules({"choice": choice, "reason": reason, "confidence": "medium"}, SHEET, "cost")
    assert say(1, "They like corners.") is None and say(1, "It wins at odds of 1.26.") is None          # its own odds are no reason
    assert say(1, "They take 7.4 corners a game.")["choice"] == 1 and say(2, "They look stronger.")["choice"] == 2


def test_a_second_choice_is_read_and_checked():
    c = lambda x: llm._clean({"choice": 1, "reason": "x", **x}, 3)
    assert c({"second": 3})["second"] == 2 and all("second" not in c(x) for x in ({"second": 1}, {"second": 9}, {"second": None}, {"second": True}, {}))


def test_the_ais_second_choice_keeps_the_page_varied(client, con, arsenal, monkeypatch):
    _put(con, future(arsenal, 30), *range(1, 13))
    store.save_settings(con, groq_key="k", groq_on=True)
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **k: json.dumps({"games": [{"id": g["id"], "choice": 1, "second": 2, "reason": "Few goals are likely.", "confidence": "medium"}
                                                                                for g in json.loads(m[1]["content"])["games"]]}))
    html = client.get("/quick").get_data(as_text=True)
    assert html.count("second choice for this game") >= 3 and "first pick was" in html


# ---- what each type gives back ----

def test_the_best_bet_of_every_type_is_kept_and_settled(client, con, arsenal):
    ev = future(arsenal, 30)
    _put(con, ev, 1)
    kept = {r["type"]: r for r in con.execute("SELECT * FROM type_log")}
    assert {"goals", "result", "players", "corners"} <= set(kept) and all(r["prob"] >= bet_types.SURE for r in kept.values())
    assert all(d["waiting"] for d in record.by_type(con)) if record.by_type(con) else True
    con.execute("UPDATE events SET start_ms=?", (int(time.time() * 1000) - 4 * 3600000,))
    store.save_result(con, "sr:match:1", 1, 0, 1, 1)                     # 2:1, as it ended
    con.commit()
    got = {d["name"]: d for d in record.by_type(con)}
    assert got["Goals"]["n"] == 1 and got["Goals"]["won"] == 1 and got["Goals"]["back"] == pytest.approx(100 * kept["goals"]["odds"])
    assert got["Who wins"]["won"] == 1 and got["Corners"]["n"] == 0 and got["Corners"]["waiting"] == 1
    html = client.get("/my-results?view=picks").get_data(as_text=True)
    assert "Which types of bet pay back more?" in html and "too few to judge" in html


def test_deleting_a_game_deletes_its_bets(con, arsenal):
    _put(con, future(arsenal, 30), 1)
    store.delete_event(con, "sr:match:1")
    assert not con.execute("SELECT 1 FROM type_bets").fetchone() and not con.execute("SELECT 1 FROM type_log").fetchone()


def test_two_hundred_games_open_fast(con, arsenal):
    _put(con, future(arsenal, 30), 1)
    cols = [r["name"] for r in con.execute("PRAGMA table_info(type_bets)")]
    rows = [tuple(r) for r in con.execute("SELECT * FROM type_bets")]
    ids = [f"sr:match:{i}" for i in range(2, 201)]
    con.executemany(f"INSERT INTO type_bets VALUES({','.join('?' * len(cols))})", [(e, *r[1:]) for e in ids for r in rows])
    t = time.time()
    got = bet_types.load(con, ["sr:match:1", *ids])
    assert len(got) == 200 and time.time() - t < 6


@pytest.mark.strong
def test_every_type_competes_on_value_singles_but_not_in_slips(client, con, arsenal):
    from app.routes import simple as page
    _put(con, future(arsenal, 30), *range(1, 21))
    now, f = int(time.time() * 1000), choice.parse({}, None, "fb")
    (_, cands), *_ = _find(con)
    fit = {c["type"] for c in cands if choice.fits(c, f) and c["cost"] <= 7}
    assert {"result", "goals", "team_goals", "halves", "corners", "cards", "team_stats", "combos", "timing", "players"} <= fit
    assert all(c["prob"] >= .8 for c in cands if choice.fits(c, f))
    pool, *_ = page._pool(con, ("fb",), now, now + 5 * 86400000, f, set())
    assert pool and not {c["type"] for g in pool for c in g} & set(bet_types.UNSEEN)


@pytest.mark.strong
def test_the_lists_and_the_slips_are_a_blend_of_80s_and_90s(client, con, arsenal):
    from app.routes import simple as page
    _put(con, future(arsenal, 30), *range(1, 41))
    probs = lambda url: [float(x) for x in re.findall(r'data-prob="([\d.]+)"', client.get(url).get_data(as_text=True))]
    p = probs("/quick")
    assert len(p) == 40 and min(p) >= .8 and 12 <= sum(x >= .9 for x in p) <= 28 and p == sorted(p, reverse=True)
    p = probs("/markets")
    assert 0 < sum(x >= .9 for x in p) < len(p)
    assert min(probs("/quick?f=1&minp=90")) >= .9                                              # his own choice is not blended
    now, f = int(time.time() * 1000), choice.parse({}, None, "fb")
    pool, *_ = page._pool(con, ("fb",), now, now + 5 * 86400000, f, set())
    _, got = page._reach(pool, 2.0, 0)
    mix = page._mixed(pool, 2.0, got)
    wins = lambda x: __import__("math").prod(c["prob"] for c in x)
    assert 0 < sum(c["prob"] >= .9 for c in mix) < len(mix) and wins(mix) >= .9 * wins(got) and len({c["event_id"] for c in mix}) == len(mix)
    b = lambda p, o, cost: {"prob": p, "odds": o, "cost": cost}
    a, z = b(.85, 1.15, 2), b(.94, 1.05, 1.5)
    assert {choice.blend(f"g{i}", [a, z], f)[0]["prob"] for i in range(20)} == {.85, .94}
    assert all(choice.blend(f"g{i}", [a, {**z, "cost": 6}], f) == [a] for i in range(20))       # a kind that costs much more is not forced in
