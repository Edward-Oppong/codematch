"""Settling from the course of a game, My codes, Clear data, fixing every code with suggestions, and Rollover (Eddie, 31 Dec 2026)."""
import json
import re
import time

import pytest

from app import store
from app.analysis import check, course, llm, record, rollover, settle, shared
from app.db import connect
from app.routes import slips
from app.sources.sportybet import importer, parse
from conftest import future
from test_slips import _get, _leg, _dear, game, hub, con  # noqa: F401

pytestmark = pytest.mark.strong
HERE = {"Origin": "http://localhost"}


def _st(market, pick, res, spec="", sport="sr:sport:1", **per):
    return course.status({"market": market, "pick": pick, "specifier": spec, "sport_id": sport}, res, per or None)


# ---- settling ----
def test_the_score_settles_what_it_proves_and_nothing_else():
    assert _st("Away Team To Score 3 or More Goals in a Row", "No", (0, 1, 0, 1)) == "won"            # two goals can't be three in a row
    assert _st("Away Team To Score 3 or More Goals in a Row", "No", (0, 2, 0, 1)) == "lost"           # three goals, none against
    assert _st("Away Team To Score 3 or More Goals in a Row", "No", (1, 2, 0, 1)) is None
    assert _st("Any Team to lead by 1 Goal", "Yes", (0, 0, 1, 1)) == "won" and _st("Any Team to lead by 1 Goal", "Yes", (0, 0, 0, 0)) == "lost"
    assert _st("Home Team to lead by 2 Goals", "No", (2, 0, 0, 2)) == "lost" and _st("Home Team to lead by 2 Goals", "No", (1, 0, 1, 2)) is None
    early = "minsnr=10|total=1.5"
    assert [_st("Over/Under - Early Goals", "Over 1.5", r, early) for r in ((1, 0, 1, 0), (0, 0, 0, 0), (0, 0, 1, 0))] == ["won", "lost", None]
    assert _st("Double Chance - 1UP", "Home or Draw", (0, 0, 0, 2)) == "lost" and _st("Double Chance - 1UP", "Home or Draw", (1, 0, 0, 2)) == "won"
    assert _st("Corners in the rain", "Yes", (1, 0, 0, 0)) is None


def test_the_order_of_the_goals_settles_the_rest():
    order = [("a", 4), ("h", 20), ("a", 30), ("a", 60), ("a", 80)]
    assert _st("Away Team To Score 3 or More Goals in a Row", "No", (1, 2, 0, 2), goals=order) == "lost"
    assert _st("Over/Under - Early Goals", "Over 1.5", (1, 0, 0, 0), "minsnr=10|total=1.5", goals=[("h", 10)]) == "won"
    assert _st("Over/Under - Early Goals", "Over 1.5", (1, 0, 0, 0), "minsnr=10|total=1.5", goals=[("h", 11)]) == "lost"
    assert _st("Home Team to lead by 2 Goals", "No", (2, 1, 0, 1), goals=[("h", 5), ("h", 9), ("a", 40), ("a", 70)]) == "lost"
    assert _st("Home Team to lead by 2 Goals", "No", (2, 1, 0, 1), goals=[("h", 5)]) is None             # a log that does not fit the score is not used


def test_quarters_and_overtime_of_basketball():
    bb = {"sport": "sr:sport:2"}
    assert _st("Home To Win All Quarters", "No", (40, 45, 50, 40), **bb) == "won"                        # lost the first half
    assert _st("Home To Win All Quarters", "No", (50, 40, 50, 40), **bb) is None
    qs = [[20, 10], [30, 30], [25, 20], [25, 20]]
    assert _st("Home To Win All Quarters", "No", (50, 40, 50, 40), quarters=qs, **bb) == "won"
    assert _st("Team To Win All Quarters", "None", (50, 40, 50, 40), quarters=[[20, 10], [30, 29], [25, 20], [25, 20]], **bb) == "lost"
    assert _st("Home To Win Both Halves", "No", (50, 40, 50, 40), **bb) is None and _st("Home To Win Both Halves", "No", (50, 40, 50, 40), went_ot=False, **bb) == "lost"
    college = {"matchStatus": "Ended", "sport": {"id": "sr:sport:2"}, "gameScore": ["30:35", "38:33"]}
    assert parse.detailed_score(college)["went_ot"] == 1 and parse.final_score({**college, "gameScore": ["30:35", "38:33", "9:4"]}) == (30, 35, 47, 37)
    leg = {"match": "A v B", "market_id": "220", "specifier": "", "pick": "No", "market": "Will there be overtime", "sport_id": "sr:sport:2"}
    assert settle.leg_status(leg, (30, 35, 38, 43), periods=parse.detailed_score({**college, "gameScore": ["30:35", "38:43"]}) | {"went_ot": False, "reg": (68, 78)}) == "won"


def test_the_goal_log_reaches_the_settling(con):
    con.execute("INSERT INTO results VALUES('sr:match:9',1,0,0,0,1)")
    for t, who, m in ((11, "x", 8), (11, "", None), (22, "", None)):
        con.execute("INSERT INTO season_goals VALUES('s',9,1,?,?,?,?,0,0)", (t, who, who, m))
    con.commit()
    assert store.result_periods(con)["sr:match:9"]["goals"] == [("h", 8)]


# ---- My codes ----
def test_my_codes_shows_made_and_pasted_codes_and_the_score_of_now(client, con, arsenal):
    now = int(time.time() * 1000)
    m = next(m for m in arsenal["markets"] if m["id"] == "1")
    for code, start in (("MADE01", now - 3600000), ("PASTE1", now + 9 * 3600000)):
        store.save_code(con, code, [{**_leg("1", "1X2", "Home", 1.5, m["outcomes"][0]["id"], .7, ms=start), "event_id": f"sr:match:{len(code) + start % 7}", "sel_key": code}])
    eid = store.load_legs(con, "MADE01")[0]["event_id"]
    store.add_my_code(con, "MADE01")
    live = {**arsenal, "eventId": eid, "matchStatus": "2nd half", "gameScore": ["1:0", "1:1"], "playedSeconds": "63:10", "markets": []}
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": live}))
    r = client.post("/slips/check", data={"mine": "1", "what": "PASTE1"}, headers=HERE).get_json()
    assert r["go"].endswith("/my-results")
    html = client.get("/my-results").get_data(as_text=True)
    assert "MADE01" in html and "PASTE1" in html and "2:1 63'" in html and "winning now" in html and html.count(">Used</span>") == 1
    client.post("/my-codes", data={"code": "MADE01", "do": "used", "quiet": "1"})
    client.post("/my-codes", data={"code": "PASTE1", "do": "remove"})
    assert [(c["code"], c["used"]) for c in check.mine(con, now)] == [("MADE01", True)]
    r = client.post("/slips/check", data={"mine": "1", "what": ""}, headers=HERE).get_json()             # update: games being played are asked for too
    assert r["n"] == 1


def test_the_suggestions_keep_his_own_choices_and_tiny_odds_apart(client, con):
    past = int(time.time() * 1000) - 9 * 3600000
    for i, (odds, own) in enumerate(((1.5, 0), (1.5, 1), (1.02, 0))):
        con.execute("INSERT INTO shown_picks(event_id, label, sport, home, away, start_ms, mid, spec, odesc, odds, prob, own) VALUES(?,'1X2: Home','fb','A','B',?,'1','','Home',?,.7,?)", (f"sr:match:{i}", past, odds, own))
        con.execute("INSERT INTO results VALUES(?,1,0,0,0,1)", (f"sr:match:{i}",))
    con.commit()
    g = record.summary(con)[0]
    assert (g["normal"]["won"], g["own"]["won"], g["all"]["won"]) == (1, 1, 3) and g["normal"]["back"] == 150
    html = client.get("/my-results?view=picks").get_data(as_text=True)
    assert "Your own choices" in html and "Stake <input" not in html


# ---- Clear data ----
def test_cleaning_takes_what_is_over_and_keeps_every_result(client, con, arsenal):
    day = 86400000
    for i, h in ((1, -30), (2, -30), (3, 30), (4, -24 * 9)):
        importer.import_text(con, json.dumps({"bizCode": 10000, "data": {**future(arsenal, 30), "eventId": f"sr:match:{i}"}}))
        con.execute("UPDATE events SET start_ms=? WHERE event_id=?", (int(time.time() * 1000) + h * 3600000, f"sr:match:{i}"))
    con.execute("INSERT INTO results VALUES('sr:match:1',2,0,0,0,1)")
    for code, e, mine in (("OLD001", 1, 0), ("MINE01", 1, 1), ("LIVE01", 3, 0)):
        start = con.execute("SELECT start_ms FROM events WHERE event_id=?", (f"sr:match:{e}",)).fetchone()[0]
        store.save_code(con, code, [{**_leg("1", "1X2", "Home", 1.5, "1", .7, ms=start), "event_id": f"sr:match:{e}"}], source="hub")
        if mine:
            store.add_my_code(con, code)
    con.commit()
    assert store.old_counts(con) == (2, 1)                                      # game 2 has no score yet, so it waits a week
    html = client.post("/import/clear", data={"what": "old"}).get_data(as_text=True)
    assert "Cleared 2 finished games and 1 finished codes" in html
    assert {c["code"] for c in store.codes(con)} == {"MINE01", "LIVE01"} and con.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(DISTINCT event_id) FROM picks").fetchone()[0] == 2 and con.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 4
    assert record.fetched_codes(con)["won"] == 1 and store.old_counts(con) == (0, 0) and client.get("/games/sr:match:1").status_code == 200
    client.post("/import/clear", data={"what": "codes"})
    assert not store.codes(con) and not check.mine(con, 0) and 'pattern="DELETE"' in client.get("/import/").get_data(as_text=True)


# ---- fixing ----
def _row(i, prob, odds):
    return {**_leg("1", "1X2", "Home", odds, "1", prob), "event_id": f"sr:match:{100 + i}", "match": f"A{i} v B{i}"}


def test_a_long_code_is_cut_until_it_can_win(con):
    now = int(time.time() * 1000)
    d = shared.repair(con, [_row(i, .81 + i / 1000, 1.18) for i in range(20)] + [_row(50, .69, 1.4)], {}, now)
    assert d["before"]["prob"] < .02 and d["after"]["prob"] >= shared.WORTH and d["rows"][-1]["act"] == "out" and "69%" in d["rows"][-1]["why"]
    cut = [r["prob"] for r in d["rows"] if r["act"] == "cut"]
    assert cut and max(cut) <= min(r["prob"] for r in d["rows"] if r["act"] == "unknown")                 # the weakest go first
    assert not any(r["act"] == "cut" for r in shared.repair(con, [_row(i, .81, 1.18) for i in range(20)], {}, now, "odds")["rows"])


def test_a_weak_pick_is_put_to_the_ai_and_its_answer_goes_before_the_rule(con, game):
    by_game, now, ev = game
    m = next(m for m in ev["markets"] if m["id"] == "1")
    home = _leg("1", "1X2", "Home", float(m["outcomes"][0]["odds"]), m["outcomes"][0]["id"], .69)
    r = shared.repair(con, [home], by_game, now)["rows"][0]
    assert r["act"] == "swap" and r["new"]["prob"] >= .8 and r["ask"] and "69%" in r["why"]
    for choice, act in ((0, "keep"), (1, "swap"), (None, "out")):
        x = shared.repair(con, [home], by_game, now, said={r["ask"]["id"]: {"choice": choice, "reason": "So."}})["rows"][0]
        assert x["act"] == act and x["ai"] == "So."


def test_codes_are_suggested_fixed_and_checked_by_the_ai_in_steps(client, con, hub, arsenal, monkeypatch):  # noqa: F811
    _get(client, con, hub, arsenal)
    legs, now = store.load_all_legs(con), int(time.time() * 1000)
    done = slips.fixed_all(con, [r["code"] for r in slips.current(con)], legs, now)
    top = slips.suggested(done)
    assert top and len(top) <= slips.SHOWN and all(d["after"]["prob"] >= .1 and d["after"]["odds"] >= 1.4 for d in top)
    html = client.get("/slips").get_data(as_text=True)
    assert "Suggested codes" in html and html.count("Make the fixed code") + html.count("Make it again") == len(top) and all(d["code"] in html for d in done)          # none is hidden
    store.save_settings(con, groq_key="k", groq_on=True)
    n = []
    monkeypatch.setattr(llm, "_call", lambda c, m, **k: n.append(1) or json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "It fits the game.", "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]}))
    for _ in range(40):
        r = client.post("/slips/review", data={"which": "last"}).get_json()
        if not r["left"]:
            break
    assert n and not r["left"] and not r["note"] and "<b>The AI:</b> It fits the game." in client.get("/slips").get_data(as_text=True)


def test_only_shared_games_that_are_not_fresh_are_fetched(client, con, hub, arsenal):  # noqa: F811
    _, add, _, _ = _get(client, con, hub, arsenal)
    kept, count = store.get_blob(con, slips.SET)[0]["codes"], {}
    for c in kept:
        for e in {l["event_id"] for l in store.load_legs(con, c)}:
            count[e] = count.get(e, 0) + 1
    assert len(add) == sum(v >= 2 for v in count.values())
    _, again, _, _ = _get(client, con, hub, arsenal)
    assert not again
    one = next(c for c in kept if any(count[l["event_id"]] == 1 for l in store.load_legs(con, c)))
    assert client.post("/slips/prepare", data={"code": one}, headers=HERE).get_json()["n"] == sum(count[l["event_id"]] == 1 for l in store.load_legs(con, one))
    assert client.post("/slips/fetch", data={"how": "hub", "n": 5, "lmax": 500}, headers=HERE).status_code == 400


# ---- Rollover ----
def test_the_first_plan_is_practice_and_a_loss_ends_it(client, con, arsenal):
    for i in (1, 2):
        importer.import_text(con, json.dumps({"bizCode": 10000, "data": {**future(arsenal, 5 + i), "eventId": f"sr:match:{i}", "homeTeamName": f"H{i}", "awayTeamName": f"A{i}"}}))
    html = client.get("/rollover/").get_data(as_text=True)
    assert "Start a practice plan" in html and "Chance of getting there" in html and '<option>7</option>' in html and "<option>8" not in html
    client.post("/rollover/", data={"do": "start", "amount": "50", "days": "30"})
    p = rollover.load(con)["plans"][0]
    assert p["practice"] and p["days"] == 7
    html = client.get("/rollover/").get_data(as_text=True)
    eid = re.search(r'name="event" value="([^"]+)"', html).group(1)
    client.post("/rollover/", data={"do": "take", "event": eid})
    client.post("/rollover/", data={"do": "take", "event": eid})                                # a second press changes nothing
    d = rollover.load(con)
    p = d["plans"][0]
    assert p["state"] == "playing" and len(p["steps"]) == 1 and 1.15 <= p["steps"][0]["odds"] <= 1.6
    assert "Do not place these bets" in client.get("/rollover/").get_data(as_text=True)
    assert rollover.judge(con, p, "won") and p["state"] == "won" and p["pot"] == round(50 * p["steps"][0]["odds"], 2)
    pot = p["pot"]
    rollover.go_on(p, "half")
    assert p["state"] == "ready" and abs(p["kept"] + p["pot"] - pot) < .02
    rollover.take(p, {k: v for k, v in p["steps"][0].items() if k not in ("stake", "status")})
    rollover.judge(con, p, "lost")
    assert p["state"] == "lost" and p["pot"] == 0 and rollover.now(d) is None and rollover.practised(d)
    rollover.save(con, d)
    html = client.get("/rollover/").get_data(as_text=True)
    assert "is over" in html and 'name="practice"' in html and "double" not in html.lower() and "win it back" not in html.lower()


def test_the_table_is_plain_multiplication():
    t = rollover.table(50, 1.2, .8)
    assert len(t) == 7 and round(t[4]["have"]) == 124 and round(t[4]["chance"], 2) == .33
