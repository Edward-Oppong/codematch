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
    html = client.get("/slips").get_data(as_text=True)                                       # opening the page is enough
    assert n and "<b>The AI:</b> It fits the game." in html and "Make the" in html
    done = slips.fixed_all(con, [r["code"] for r in slips.current(con)], legs, now)
    shown = [d for d in slips.suggested(done, True) if not shared.unseen(d)]
    assert shown and html.count("Make the fixed code") + html.count("Make it again") == len(shown) and "could not check" not in html


def test_codes_the_ai_could_not_check_are_not_suggested(client, con, hub, arsenal, monkeypatch):  # noqa: F811
    _get(client, con, hub, arsenal)
    store.save_settings(con, groq_key="k", groq_on=True)

    def dead(*a, **k):
        raise llm.LLMError("no answer today")
    monkeypatch.setattr(llm, "_call", dead)
    html = client.get("/slips").get_data(as_text=True)
    assert "could not check the best codes to the end" in html and "Make the" not in html and "Make it again" not in html and "Try again" in html
    html = client.get("/slips?view=games").get_data(as_text=True)
    assert 'name="sel"' not in html and "not checked by the AI" in html


def test_shared_games_offer_only_what_the_ai_approved(client, con, hub, arsenal, monkeypatch):  # noqa: F811
    _get(client, con, hub, arsenal)
    store.save_settings(con, groq_key="k", groq_on=True)
    n = []

    def call(c, m, **k):
        return json.dumps({"games": [{"id": g["id"], "choice": None if not n.append(1) and len(n) == 1 else 1, "reason": "So it is.", "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]})
    monkeypatch.setattr(llm, "_call", call)
    html = client.get("/slips?view=games").get_data(as_text=True)
    assert n and "The AI left it out: So it is." in html and 'name="sel"' in html


def _paste(client, con, hub, arsenal):
    """Two real codes, pasted with one that SportyBet does not know, with their games. Returns the two."""
    _get(client, con, hub, arsenal)
    now = int(time.time() * 1000)
    two = [r["code"] for r in slips.current(con)][:2]
    from app.routes.slips import chosen
    add, said = chosen(con, {"slips": {"codes": [*two, "GONE99"], "want": 3, "had": [], "since": 0}})
    assert "2 codes in" in said and now
    return two


def test_pasted_codes_show_every_game_and_its_chance(client, con, hub, arsenal):  # noqa: F811
    r = client.post("/slips/fetch", data={"how": "paste", "codes": "AB12CD"}, headers=HERE)
    from app.routes import bridge
    assert r.status_code == 200 and bridge._job(con)["redirect_to"] == "/slips?view=each"
    two = _paste(client, con, hub, arsenal)
    html = client.get("/slips?view=each").get_data(as_text=True)
    legs = store.load_all_legs(con)
    assert html.count('class="card fixed code-report"') == 2 and "SportyBet did not give GONE99" in html and html.count("Fix to these odds") == 2
    for c in two:
        assert f'id="{c}"' in html and all(l["match"].replace("'", "&#39;") in html or l["match"] in html for l in legs[c])
    assert client.post("/slips/prepare", data={"code": two[0], "goal": "x"}, headers=HERE).status_code == 400


def test_points_of_a_college_game_read_as_words():
    from app.analysis import words
    assert words.say("Weber State Wildcats Over/Under (incl. overtime) 74.5: Over 74.5", "Weber State Wildcats", "B", None, True) == "Weber State Wildcats to score more than 74.5 points"
    assert words.say("Over/Under (incl. overtime) 150.5: Under 150.5", "A", "B", None, True) == "Both teams together score fewer than 150.5 points"


def test_a_weak_pick_says_why(client, con, hub, arsenal):  # noqa: F811
    from app.analysis import weak
    two = _paste(client, con, hub, arsenal)
    html = client.get("/slips?view=each").get_data(as_text=True)
    assert "is the favourite: by the odds it wins 69%" in html and html.count("It loses about") == html.count(">weak</small>") > 1 and html.count("One wrong pick loses the whole code") == 2
    assert "It loses about" in client.get(f"/slips/fix?code={two[0]}").get_data(as_text=True)
    pic = {"home_win_pct": 69, "draw_pct": 19, "away_win_pct": 12, "expected_goals_home": 2.1, "expected_goals_away": .7, "both_teams_score_pct": 44}
    say = lambda label, side=None, line=None: " ".join(weak._football(label, side, "A", "B", pic, {"home": {"last_results_newest_last": "WWLDW"}}, line))
    assert say("1X2: Home", "home") == "A is the favourite, but by the odds 19% of games like this end in a draw and 12% in a loss. A won 3 of its last 5 games."
    assert say("Total: Over 3.5", None, 3.5) == "The odds expect about 2.8 goals in this game, and the line is 3.5." and "44%" in say("BTTS: Yes")
    bb = lambda label, side, line, **p: " ".join(weak._basketball(label, side, "A", "B", p, {"home": {"points_per_game": 70.5}}, line))
    assert bb("A Over/Under: Over 74.5", "home", 74.5, expected_score="71 to 68") == "The odds expect about 71 points from A and the line is 74.5, so it needs more than a normal game. A scores 70.5 a game this season."
    row = {"sel": {"eventId": "x", "marketId": "1", "specifier": "", "outcomeId": "1"}, "prob": .39, "odds": 1.95, "cost": 24, "why": None}
    weak.explain(con, [row], [{"event_id": "x", "market_id": "1", "specifier": "", "outcome_id": "1", "match": "A v B", "market": "1X2", "pick": "Home", "sport_id": "sr:sport:1"}])
    assert row["because"] == "It loses about 6 times in 10. Its game is not fetched yet, so more is not known. Press a fix to get it. Fair odds for this chance are about 2.56, and SportyBet pays 1.95."


def test_a_code_whose_games_have_started_says_it_cannot_be_fixed(client, con, hub, arsenal):  # noqa: F811
    two = _paste(client, con, hub, arsenal)
    html = client.get("/slips?view=each").get_data(as_text=True)
    assert html.index("Let the AI fix it") < html.index("<th>Game")                            # the fixes stand above the games, not under a long list
    con.execute("UPDATE selections SET start_ms=1000 WHERE code=?", (two[0],))                 # his code of 31 Dec: the chance of that minute stood beside the old odds
    one = con.execute("SELECT rowid FROM selections WHERE code=? ORDER BY start_ms LIMIT 1", (two[1],)).fetchone()[0]
    con.execute("UPDATE selections SET start_ms=1000 WHERE rowid=?", (one,))
    con.commit()
    html = client.get("/slips?view=each").get_data(as_text=True)
    a, b = html.split('id="' + two[1])
    assert "has started, so it can't be fixed any more" in a and "Let the AI fix it" not in a and "See how this one ended" in a and "%</" not in a.split("<th>Game")[1]
    assert "A fix uses only the" in b and "Let the AI fix it" in b and "The rest wins" in b


def test_a_code_is_fixed_to_the_odds_he_wants(client, con, hub, arsenal, monkeypatch):  # noqa: F811
    _paste(client, con, hub, arsenal)
    now, legs = int(time.time() * 1000), store.load_all_legs(con)
    code = max(legs, key=lambda c: len({l["event_id"] for l in legs[c]}))
    by_game = shared.options_of(con, {l["event_id"] for l in legs[code]}, now)
    d, got = shared.to_odds(con, legs[code], by_game, now, 3.0)
    assert d and 3.0 * .99 <= d["after"]["odds"] < 4 and len({c["event_id"] for c in got}) == len(got) >= 2 and d["after"]["prob"] > d["before"]["prob"]
    none, most = shared.to_odds(con, legs[code], by_game, now, 1e9)
    assert none is None and most > 3
    store.save_settings(con, groq_key="k", groq_on=True)
    first = []

    def call(c, m, **k):
        out = []
        for g in json.loads(m[1]["content"])["games"]:
            no = not first
            first.append(g["options"][0]["label"] if "label" in g["options"][0] else 1)
            out.append({"id": g["id"], "choice": None if no else 1, "reason": "It fits.", "confidence": "medium"})
        return json.dumps({"games": out})
    monkeypatch.setattr(llm, "_call", call)
    html = client.get(f"/slips/fix?code={code}&goal=3").get_data(as_text=True)
    assert "Make the fixed code" in html and "<b>The AI:</b> It fits." in html and f"Review of code {code}" in html and "chances, not promises" in html
    assert "can&#39;t reach total odds" in client.get(f"/slips/fix?code={code}&goal=9999").get_data(as_text=True).replace("can't", "can&#39;t")


@pytest.mark.strong
def test_no_code_without_the_ai(client, con, arsenal):
    _today(con, arsenal, 2)
    sel = {"eventId": "sr:match:1", "marketId": "1", "specifier": "", "outcomeId": "1"}
    r = client.post("/codes/make", data={"sel": json.dumps(sel)})
    assert r.status_code == 400 and "The AI is off" in r.get_json()["error"]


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
def _put(con, arsenal, ids, hours):
    for i in ids:
        importer.import_text(con, json.dumps({"bizCode": 10000, "data": {**future(arsenal, hours), "eventId": f"sr:match:{i}", "homeTeamName": f"H{i}", "awayTeamName": f"A{i}"}}))


def _today(con, arsenal, n=6):
    """Games on the day the next slip looks at, whatever the time of the test."""
    from app.routes import now_ms
    from app.routes import rollover as page
    start, end = page._window({"steps": []})
    _put(con, arsenal, range(1, n + 1), 30)
    con.execute("UPDATE events SET start_ms=?", ((start + end) // 2,))
    con.execute("UPDATE picks SET start_ms=?", ((start + end) // 2,)) if "start_ms" in [r["name"] for r in con.execute("PRAGMA table_info(picks)")] else None
    con.commit()
    return now_ms()


def test_a_target_and_days_become_odds_a_day(client):
    ways = rollover.options(50, 3, 6, target=200)
    assert [w["days"] for w in ways] == [3, 4, 5, 6] and round(ways[0]["odds"], 2) == 1.59 and all(abs(w["end"] - 200) < .01 for w in ways)
    same = rollover.options(50, 5, 5, odds=1.5)[0]
    assert round(same["end"]) == 380 and same["chance"] < 1 / 1.5 ** 5 and same["back"] < 100
    assert not rollover.options(50, 10, 20, target=60)                                       # under 1.10 a day: fewer days are enough
    html = client.get("/rollover/?amount=50&how=target&target=200&d1=3&d2=6").get_data(as_text=True)
    assert "Choose your plan" in html and html.count('value="start">Practice') == 4 and "Likeliest" not in html          # all about the same
    assert "Likeliest" in client.get("/rollover/?amount=50&how=odds&odds=1.5&d1=3&d2=6").get_data(as_text=True)
    for q, said in (("amount=50&how=target&target=20&d1=3&d2=3", "must be more than"), ("amount=50&how=odds&odds=1.01&d1=3&d2=3", "from 1.10 to 20"), ("amount=50&how=odds&odds=1.5&d1=9&d2=3", "lower number first")):
        assert said in client.get(f"/rollover/?{q}").get_data(as_text=True)


def test_every_day_brings_a_slip_for_the_odds_of_the_plan(client, con, arsenal, monkeypatch):
    _today(con, arsenal)
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "4"})
    p = rollover.load(con)["plans"][0]
    assert p["practice"] and (p["days"], p["odds"], p["target"]) == (4, 1.5, None)
    html = client.get("/rollover/").get_data(as_text=True)
    assert "How the plan is going" in html and "Not reviewed by the AI" in html
    slip = re.search(r'name="slip" value="([^"]+)"', html).group(1)
    client.post("/rollover/", data={"do": "take", "slip": "something else"})
    assert not rollover.load(con)["plans"][0]["steps"]
    client.post("/rollover/", data={"do": "take", "slip": slip})
    client.post("/rollover/", data={"do": "take", "slip": slip})                              # a second press changes nothing
    d = rollover.load(con)
    p = d["plans"][0]
    s = p["steps"][0]
    assert p["state"] == "playing" and len(p["steps"]) == 1 and 1.5 * .96 <= s["odds"] <= 1.5 * 1.12 and len(s["picks"]) >= 2 and all(c["prob"] >= .9 for c in s["picks"]) and len({c["event_id"] for c in s["picks"]}) == len(s["picks"])
    assert "do not place these bets" in client.get("/rollover/").get_data(as_text=True)
    for c in s["picks"]:
        c["status"] = "won"
    assert rollover.judge(con, p) and p["state"] == "won" and p["pot"] == round(50 * s["odds"], 2)
    rollover.save(con, d)
    html = client.get("/rollover/").get_data(as_text=True)
    assert html.index("Stop and keep it") < html.index("Go to day 2 with everything")
    client.post("/rollover/", data={"do": "all"})
    from app.routes import rollover as page
    p = rollover.load(con)["plans"][0]
    assert page._window(p)[0] > max(c["start_ms"] for c in s["picks"])                         # one slip a day: the next one is for another day
    html = client.get("/rollover/").get_data(as_text=True)
    assert "Get the fixtures of day 2" in html and "make the code" not in html and "<b>Day 2</b><span>Now" in html and "1 of 1 slips won" in html and f"After day 1 you have <b>{50 * s['odds']:.2f}</b>. The plan said 75.00" in html


def test_two_plans_run_beside_each_other_on_different_games(client, con, arsenal):
    _today(con, arsenal, 16)
    start = lambda **k: client.post("/rollover/?new=1", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "4", **k})
    plan = lambda r: r.headers["Location"].split("plan=")[1]
    one, two = plan(start()), plan(start(amount="20", odds="1.3"))
    assert one != two
    page = lambda i: client.get(f"/rollover/?plan={i}").get_data(as_text=True)
    for i in (one, two):
        slip = re.search(r'name="slip" value="([^"]+)"', page(i)).group(1)
        client.post(f"/rollover/?plan={i}", data={"do": "take", "slip": slip})
    a, b = rollover.load(con)["plans"]
    assert a["state"] == b["state"] == "playing" and (a["amount"], b["amount"]) == (50, 20)
    assert not {c["event_id"] for c in a["steps"][0]["picks"]} & {c["event_id"] for c in b["steps"][0]["picks"]}
    html = page(one)
    assert "New rollover" in html and "50.00 at 1.50 a day" in html and "20.00 at 1.30 a day" in html and "In play: <b>50.00</b>" in html and "In play: <b>20.00</b>" in page(two)
    d = rollover.load(con)                                                                      # the other one loses while he looks at this one
    for c in d["plans"][1]["steps"][0]["picks"]:
        c["status"] = "lost"
    rollover.save(con, d)
    assert "lost on day 1" in page(one) and "this plan is over" in page(two) and "lost on day 1" not in page(one)
    start(), start()
    assert "is the most at a time" in page(one)
    start()
    assert len(rollover.alive(rollover.load(con))) == 3


def test_the_ai_works_for_the_page_he_opens_and_finishes(app, client, con, arsenal, monkeypatch):
    from app.routes import activity
    _today(con, arsenal)
    store.save_settings(con, groq_key="k", groq_on=True)
    con.commit()
    started = []
    monkeypatch.setattr(activity, "_STATE", {"want": [], "now": None, "id": None, "done": 0, "total": 0, "last": {}, "stop": None})
    monkeypatch.setattr(activity.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: started.append(1)})())
    monkeypatch.setitem(app.config, "TESTING", False)
    client.get("/my-results"), client.get("/import/")
    assert not started                                                                         # pages of other things ask it nothing
    html = client.get("/quick").get_data(as_text=True)
    assert "The AI is looking at" in html and started == [1]
    n, left = map(int, re.search(r'id="where-games"><b>(\d+) games? ha\w+ a good bet:</b> 0 are picks below, (\d+) still being checked', html).groups())
    assert n == left and f"looking at {left} more game" in html and f"0 of {n} done" in html       # one count, so the two never disagree (his screenshot, 2 Jan 2027)
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "4"})
    html = client.get("/rollover/").get_data(as_text=True)
    assert "The AI is checking the slip of this day" in html and "Take this slip" not in html and len(started) == 2
    client.get("/rollover/")
    assert len(started) == 2                                                                   # once is enough
    first = activity._STATE["want"][0]
    other, ran = {**first, "sport": "bb"}, []                                                  # the list of another page goes first, and this one is finished after it
    activity._STATE.update(want=[first], now="starting")

    def warm(db, sport, *a, **k):
        ran.append(sport)
        if len(ran) == 1:
            activity.request_review(app, [other])
    monkeypatch.setattr(activity, "warm", warm)
    activity._work("x")
    assert ran == ["fb", "bb", "fb"] and activity._STATE["now"] is None


def test_one_press_takes_the_slip_and_builds_its_code(client, con, arsenal, monkeypatch):
    store.save_settings(con, groq_key="k", groq_on=True)
    monkeypatch.setattr(llm, "_call", lambda c, m, **k: json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "It fits.", "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]}))
    _today(con, arsenal, 9)
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "2"})
    html = client.get("/rollover/").get_data(as_text=True)
    slip = re.search(r'name="slip" value="([^"]+)"', html).group(1)
    assert client.post("/rollover/code", data={"slip": "another"}).status_code == 400 and not rollover.load(con)["plans"][0]["steps"]
    job = client.post("/rollover/code", data={"slip": slip}).get_json()
    p = rollover.load(con)["plans"][0]
    assert p["state"] == "playing" and job["codes"] == 1 and job["n"] == len(p["steps"][0]["picks"])
    from app.routes import bridge
    j = bridge._job(con)
    assert j["rollover"] == {"plan": p["id"], "day": 1} and j["next"] == "code"
    gone = j["check"].pop()                                                                    # one pick fell out at the last check
    j["check"][0]["odds"] = 1.01
    j.update(status="fetching", next=None, msgs=[[True, "Booking code AB12CD made on SportyBet."]])
    bridge._save(con, j)
    monkey = bridge._from_button
    bridge._from_button = lambda c: None
    try:
        client.post(f"/bridge/done?job={j['id']}&failed=0")
    finally:
        bridge._from_button = monkey
    s = rollover.load(con)["plans"][0]["steps"][0]
    assert s["code"] == "AB12CD" and len(s["picks"]) == job["n"] - 1 and s["odds"] == __import__("math").prod(c["odds"] for c in s["picks"]) and gone["match"] in s["notes"][0]
    html = client.get("/rollover/").get_data(as_text=True)
    assert "Code AB12CD" in html and "This is practice, so do not bet it" in html and "Make the booking code" not in html
    client.post("/rollover/", data={"do": "back"})                                             # no game has started, so he may take another
    assert rollover.load(con)["plans"][0]["state"] == "ready" and not rollover.load(con)["plans"][0]["steps"]


def test_a_rollover_game_without_a_score_can_be_marked(client, con, arsenal):
    _today(con, arsenal, 9)
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "2"})
    slip = re.search(r'name="slip" value="([^"]+)"', client.get("/rollover/").get_data(as_text=True)).group(1)
    client.post("/rollover/", data={"do": "take", "slip": slip})
    assert "No score yet. Get the final scores first" not in client.get("/rollover/").get_data(as_text=True)       # not before the game
    d = rollover.load(con)
    s = d["plans"][0]["steps"][0]
    s["code"] = "AB12CD"
    for c in s["picks"]:
        c["start_ms"] = int(time.time() * 1000) - 4 * 3600000
    rollover.save(con, d)
    html = client.get("/rollover/").get_data(as_text=True)
    assert "No score yet. Get the final scores first, or say it yourself." in html and "Get the final scores</button>" in html
    client.post("/rollover/", data={"do": "won", "pick": "0"})
    assert rollover.load(con)["plans"][0]["steps"][0]["picks"][0]["status"] == "won"
    for c in s["picks"][1:]:                                                                     # said on the page of the code: the plan knows it too
        x = c["sel"]
        store.set_leg_result(con, "AB12CD", f'{x["eventId"]}|{x["marketId"]}|{x.get("specifier") or ""}|{x["outcomeId"]}', "won")
    client.get("/rollover/")
    assert rollover.load(con)["plans"][0]["state"] == "won"


def test_a_won_day_opens_the_next_one_with_new_fixtures(client, con, arsenal):
    from app.routes import bridge, rollover as page
    from test_calendar import click
    _today(con, arsenal, 9)
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "3"})
    slip = re.search(r'name="slip" value="([^"]+)"', client.get("/rollover/").get_data(as_text=True)).group(1)
    client.post("/rollover/", data={"do": "take", "slip": slip})
    assert client.post("/bridge/rollover-day", headers=HERE).status_code == 400                # not while a slip is being played
    d = rollover.load(con)
    for c in d["plans"][0]["steps"][0]["picks"]:
        c["status"] = "won"
    rollover.judge(con, d["plans"][0])
    rollover.save(con, d)
    html = client.get("/rollover/").get_data(as_text=True)
    assert "<b>Day 1</b><span>Won" in html and "Go to day 2 with everything" in html and "<b>Day 3</b><span>To come" in html
    client.post("/rollover/", data={"do": "all"})
    html = client.get("/rollover/").get_data(as_text=True)
    assert "Get the fixtures of day 2" in html and "No fetched game" in html
    start, end = page._window(rollover.load(con)["plans"][0])
    games = {}
    for i in range(12):
        g = {"bizCode": 10000, "data": json.loads(json.dumps(arsenal))}
        g["data"].update(eventId=f"sr:match:{8800 + i}", homeTeamName=f"New{i}", awayTeamName=f"Team{i}", estimateStartTime=start + 3600000 * (i % 9 + 1))
        games[str(8800 + i)] = g

    def answer(url):
        if "pcUpcomingEvents" in url:
            if "sport%3A2" in url:
                return {"bizCode": 10000, "data": {"totalNum": 0, "tournaments": []}}
            market = {"id": "1", "outcomes": [{"id": str(k), "odds": o, "isActive": 1} for k, o in ((1, "2.00"), (2, "3.60"), (3, "4.20"))]}
            ev = lambda k, g, t: {"eventId": f"sr:match:{k}", "estimateStartTime": t, "homeTeamName": g["data"]["homeTeamName"], "awayTeamName": g["data"]["awayTeamName"], "totalMarketSize": 300,
                                  "sport": {"id": "sr:sport:1", "category": {"name": "X", "tournament": {"id": "sr:tournament:9", "name": "L"}}}, "markets": [market]}
            far = ev("9999", games["8800"], end + 3600000)
            return {"bizCode": 10000, "data": {"totalNum": 13, "tournaments": [{"id": "sr:tournament:9", "name": "L", "categoryName": "X", "events": [ev(k, g, g["data"]["estimateStartTime"]) for k, g in games.items()] + [far]}]}}
        m = re.search(r"sr(?:%3A|:)match(?:%3A|:)(\d+)", url)
        return games.get(m.group(1)) if m and "factsCenter" in url else None
    r = client.post("/bridge/rollover-day", headers=HERE).get_json()
    from app.sources.sportybet.snippets import BUTTON_VERSION
    k = bridge.key(con)
    todo, asked = list(client.get(f"/bridge/job?v={BUTTON_VERSION}&k={k}", headers={"Origin": "https://www.sportybet.com"}).get_json()["requests"]), []
    while todo:
        q = todo.pop(0)
        asked.append(q["url"])
        body = answer(q["url"])
        if body is not None:
            todo += client.post(f"/bridge/import?job={r['id']}&k={k}", data=json.dumps(body), headers={"Origin": "https://www.sportybet.com"}).get_json()["add"]
        if not todo:
            todo += client.post(f"/bridge/done?job={r['id']}&failed=0&k={k}", headers={"Origin": "https://www.sportybet.com"}).get_json().get("add") or []
    assert sum("pcUpcomingEvents" in u for u in asked) == 2 and not any("9999" in u for u in asked)     # both sports, and only games of that day
    st = client.get(f"/bridge/status?job={r['id']}").get_json()
    assert sum("match_info" in u for u in asked) == 12                                          # the stats of every game of the day are asked for
    assert st["redirect_to"].startswith("/rollover/?plan=") and "12 games in with every market" in st["summary"]
    html = client.get("/rollover/").get_data(as_text=True)
    assert "New" in html and "Take this slip" in html and "Get fresh fixtures for day 2" in html


def test_the_slip_uses_games_with_team_stats_first_and_says_what_the_ai_had(client, con, arsenal, monkeypatch):
    from app.analysis import dossier, today
    _today(con, arsenal, 16)
    have = {f"sr:match:{i}" for i in range(1, 17) if i % 2 == 0}
    monkeypatch.setattr(today, "stats_state", lambda c, g: ("found", "") if g["event_id"] in have else ("not asked", ""))
    real = dossier.build
    monkeypatch.setattr(dossier, "build", lambda c, h, a, s, e=None, **k: {"found": True, "home": {"goals_scored_per_game": 1.7}} if e in have else real(c, h, a, s, e, **k))
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "2"})
    html = client.get("/rollover/").get_data(as_text=True)
    assert html.count("team stats read") >= 5 and "team stats not fetched" not in html and "Get team stats for" not in html
    store.save_settings(con, groq_key="k", groq_on=True)
    told = []

    def call(c, m, **k):
        games = json.loads(m[1]["content"])["games"]
        told.extend(g.get("stats") for g in games)
        return json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "It fits.", "confidence": "medium"} for g in games]})
    monkeypatch.setattr(llm, "_call", call)
    client.get("/rollover/")
    assert told and all(x and x["home"]["goals_scored_per_game"] == 1.7 for x in told)            # the stats are on the sheet the AI reads
    have.clear()
    from app.routes import activity
    activity._WORK.clear()
    html = client.get("/rollover/").get_data(as_text=True)
    assert "team stats not fetched" in html and "Get team stats for" in html
    eids = re.findall(r'name="eid" value="([^"]+)"', html)
    r = client.post("/bridge/stats-games", data={"eid": eids, "plan": "123"}, headers=HERE)
    from app.routes import bridge
    assert r.status_code == 200 and bridge._job(con)["redirect_to"] == "/rollover/?plan=123"


def test_a_rollover_can_be_deleted_and_its_result_still_counts(client, con, arsenal):
    _today(con, arsenal, 9)
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "2"})
    assert "Delete this rollover" in client.get("/rollover/").get_data(as_text=True)
    client.post("/rollover/", data={"do": "delete"})
    assert not rollover.load(con)["plans"]                                                      # nothing was played: it is gone
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "odds", "odds": "1.5", "d1": "2"})
    d = rollover.load(con)
    d["plans"][0].update(state="lost", pot=0.0, steps=[{"stake": 50, "odds": 1.5, "prob": .6, "status": "lost", "picks": [{"odds": 1.5, "status": "lost", "match": "A v B", "say": "x"}]}])
    rollover.save(con, d)
    pid = d["plans"][0]["id"]
    assert "this plan is over" in client.get("/rollover/").get_data(as_text=True)
    client.post(f"/rollover/?plan={pid}", data={"do": "delete"})
    html = client.get("/rollover/").get_data(as_text=True)
    assert "this plan is over" not in html and "0 of 1 slips won" in html


def test_the_plan_is_followed_day_by_day():
    step = lambda stake, odds, status: {"stake": stake, "odds": odds, "prob": .6, "status": status, "picks": [{"odds": odds, "status": status}]}
    p = {"amount": 100, "odds": 1.5, "days": 4, "kept": 0, "state": "lost", "steps": [step(100, 1.6, "won"), step(80, 1.5, "won"), step(120, 1.5, "lost")]}      # half kept after day 1
    rows = rollover.track(p)
    assert [r["have"] for r in rows] == [160, 200, 80, None] and [round(r["plan"], 2) for r in rows] == [150, 225, 337.5, 506.25]
    r = rollover.record({"plans": [p]})
    assert (r["slips"], r["won"], round(r["due"], 1), r["lost_plans"]) == (3, 2, 1.8, 1) and rollover.record({"plans": []}) is None


def test_a_slip_has_several_strong_games_near_the_odds_of_the_day():
    c = lambda i, odds, prob: {"event_id": f"g{i}", "odds": odds, "prob": prob}
    pool = [[c(i, 1.5, .655), c(i, 1.15, .845), c(i, 1.07, .915)] for i in range(9)]
    got, strong = rollover.build(pool, 1.5)
    assert strong and len(got) == 6 and len({x["event_id"] for x in got}) == 6 and all(x["prob"] >= .9 for x in got)
    got, strong = rollover.build(pool[:4], 1.5)
    assert not strong and len(got) >= 3 and all(x["prob"] >= .8 for x in got)                                                # too few games for that: 8 in 10, and the page says so
    near = [[c(i, 1.14, .85)] for i in range(6)]
    assert len(rollover.build(near, 1.5)[0]) == 3 and len(rollover.build(near, 1.5, full=True)[0]) == 4                      # 1.48 is near enough, but not on the last day to a target
    got, strong = rollover.build([[c(1, 1.5, .655)], [c(2, 1.3, .74)]], 1.5)
    assert not strong and len(got) == 1                                                                                       # both together would be far over
    assert rollover.build([[c(1, 1.12, .87)]], 1.5) == ([], False)


def test_the_ai_checks_the_slip_of_the_day(client, con, arsenal, monkeypatch):
    _today(con, arsenal)
    store.save_settings(con, groq_key="k", groq_on=True)
    monkeypatch.setattr(llm, "_call", lambda c, m, **k: json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "It fits the game.", "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]}))
    client.post("/rollover/", data={"do": "start", "amount": "50", "how": "target", "target": "150", "d1": "3"})
    client.get("/rollover/")
    monkeypatch.setattr(llm, "_call", lambda *a, **k: 1 / 0)                                                            # and what it said is kept
    html = client.get("/rollover/").get_data(as_text=True)
    assert "Approved by the AI: It fits the game." in html and "Target: 150.00" in html and "Not reviewed" not in html


def test_the_odds_follow_the_target_and_a_loss_ends_it(con):
    d = {"plans": []}
    p = rollover.start(d, 100, 3, True, target=400)
    pick = lambda odds: {"event_id": "sr:match:1", "match": "A v B", "label": "1X2: Home", "odesc": "Home", "odds": odds, "prob": .6, "start_ms": 1, "sport_id": "sr:sport:1", "sel": {"marketId": "1", "outcomeId": "1"}}
    assert round(rollover.need(p), 2) == 1.59
    rollover.take(p, [pick(2.0)])
    rollover.judge(con, p, "won")
    rollover.go_on(p, "all")
    assert round(rollover.need(p), 2) == 1.41                                                 # a good day makes the next ones easier
    rollover.take(p, [pick(2.0)])
    assert rollover.judge(con, p, "won") and p["state"] == "finished" and p["pot"] == 400       # the target is there a day early
    assert rollover.now(d) is None and rollover.practised(d)
    q = rollover.start(d, 100, 3, False, odds=1.5)
    assert not q["practice"]
    rollover.take(q, [pick(1.2), {**pick(1.25), "event_id": "sr:match:2"}])
    assert rollover.judge(con, q, "won") is False and rollover.judge(con, q, "lost", 1) and q["state"] == "lost" and q["pot"] == 0
    old = {"state": "playing", "pot": 50, "kept": 0, "days": 3, "practice": True, "steps": [{**pick(1.2), "stake": 50, "status": "open"}]}      # a plan saved by v71
    assert rollover.judge(con, old, "won") and old["pot"] == 60


def test_activity_names_the_games_the_ai_is_looking_at(con):
    from app.analysis import activity
    con.execute("DROP TABLE IF EXISTS activity")
    con.execute("CREATE TABLE activity(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, title TEXT, detail TEXT, state TEXT, ended INTEGER)")      # an older log
    games = [{"id": "a", "match": "Monza v AC Milan", "options": [{"bet": "Under 4.5 goals", "odds": 1.12}]}, {"id": "b", "match": "Brighton v Man Utd", "options": []}, {"id": "c", "match": "Como v Roma", "options": []}]
    big = activity.start(con, "groq", "Reviewing every game", "Football")
    aid = activity.start(con, "groq", "Groq reviewing 3 games", "", activity.looking(games))
    assert [g["match"] for g in activity.recent(con)[0]["games"]] == ["Monza v AC Milan", "Brighton v Man Utd", "Como v Roma"]
    activity.tell(con, big, "Football: 2 of 3 games decided")
    activity.finish(con, aid, "done", "2 decided", activity.decided(games, {"a": {"choice": 0, "reason": ""}, "b": {"choice": None, "reason": "The odds do not fit."}}))
    first, second = activity.recent(con)
    assert first["id"] == big and first["detail"] == "Football: 2 of 3 games decided"                        # what runs now stands on top
    assert [g["said"] for g in second["games"]] == ["Under 4.5 goals at 1.12", "left out: The odds do not fit.", "no usable answer yet"]


def test_every_page_gets_its_own_games_from_the_best_leagues(client, con, arsenal):
    from app.routes import bridge
    from app.sources.sportybet.snippets import BUTTON_VERSION
    soon = int(time.time() * 1000) + 6 * 3600000
    day = time.strftime("%d/%m/%Y", time.gmtime(soon / 1000))
    price = {"1": ("2.00", "3.60", "4.20"), "2": ("1.70", "3.00", "3.50")}                       # league 1 is cheap, league 2 is dear

    def listed(bb):
        ev = lambda k, t: {"eventId": f"sr:match:{k}", "estimateStartTime": soon, "homeTeamName": f"H{k}", "awayTeamName": f"A{k}", "totalMarketSize": 300,
                           "sport": {"id": "sr:sport:2" if bb else "sr:sport:1", "category": {"name": "X", "tournament": {"id": f"sr:tournament:{t}", "name": f"League {t}"}}},
                           "markets": [{"id": "1", "outcomes": [{"id": str(i), "odds": o, "isActive": 1} for i, o in zip((1, 2, 3), price[str(t)])]}]}
        return {"bizCode": 10000, "data": {"totalNum": 6, "tournaments": [{"id": f"sr:tournament:{t}", "name": f"League {t}", "categoryName": "X", "events": [ev(7700 + 10 * t + i, t) for i in range(3)]} for t in (1, 2)]}}
    for path, form, to in (("/build", {"page": "build", "which": "both", "odds": "3"}, "/build?sport=both&odds=3"), ("/markets", {"page": "markets", "which": "fb", "sport": "fb"}, "/markets?sport=fb"),
                           ("/quick", {"page": "picks", "which": "fb", "sport": "fb"}, "/quick?sport=fb&step=3")):
        assert "Get the best games" in client.get(path).get_data(as_text=True)
        r = client.post("/bridge/best-games", data={**form, "from": day, "to": day}, headers=HERE).get_json()
        k = bridge.key(con)
        todo = list(client.get(f"/bridge/job?v={BUTTON_VERSION}&k={k}", headers={"Origin": "https://www.sportybet.com"}).get_json()["requests"])
        lists = [q["url"] for q in todo]
        assert len(lists) == (2 if form["which"] == "both" else 1)
        for u in [u for u in lists if "sport%3A1" in u]:
            client.post(f"/bridge/import?job={r['id']}&k={k}", data=json.dumps(listed(False)), headers={"Origin": "https://www.sportybet.com"})
        more = client.post(f"/bridge/done?job={r['id']}&failed=0&k={k}", headers={"Origin": "https://www.sportybet.com"}).get_json()["add"]
        ids = {m for q in more for m in re.findall(r"77\d\d", q["url"])}
        assert ids == {"7710", "7711", "7712"}                                                     # the cheap league only, and nobody ticked it
        assert client.get(f"/bridge/status?job={r['id']}").status_code == 200 and to in (bridge._job(con)["redirect_to"])
    html = client.get("/build").get_data(as_text=True)
    assert "It chose 1 league" in html and "League 1 (X), football: 3 games" in html and "League 2" not in html
    assert client.post("/bridge/best-games", data={"page": "build", "from": "x", "to": day}, headers=HERE).status_code == 400


def test_two_sports_share_the_list():
    from app.routes import bridge
    fb, bb = [(1.0, i, f"f{i}", "", {}) for i in range(50)], [(5.0, i, f"b{i}", "", {}) for i in range(5)]
    got = [r[2] for r in bridge._share([fb, bb], 20)]
    assert len(got) == 20 and sum(x[0] == "b" for x in got) == 5 and got[:2] == ["f0", "b0"]
