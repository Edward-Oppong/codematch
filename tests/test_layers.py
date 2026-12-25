"""The layers between SportyBet's data and what the person sees: meaning, reasoning, wording and the final gate."""
import json

from conftest import future, make_league, upload

from app import store
from app.analysis import gate, markets, poisson, reasoning, words
from app.db import connect


def _game(client, app, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    con = connect(app.config["DB_PATH"])
    store.ensure_picks(con, [ev["eventId"]])
    rows = [dict(r) for r in con.execute("SELECT * FROM picks WHERE event_id=?", (ev["eventId"],))]
    return ev, con, rows


def test_priced_picks_are_sane_and_meanings_consistent(client, app, arsenal):
    ev, con, rows = _game(client, app, arsenal)
    assert len(rows) > 500
    for r in rows:
        assert r["odds"] > 1.0 and 0 < r["prob"] <= 1
        assert abs(r["ret"] - (r["odds"] * r["prob"] + (r["push_prob"] or 0))) < 0.02
    infos = [reasoning._mask_obj(r["label"], r) for r in rows if not r["cond"]]
    infos = [i for i in infos if i]
    assert all(not (i["win"] & i["push"]) for i in infos)


def test_devig_only_where_outcomes_split_the_results(client, app, arsenal):
    """Goal Bounds / Multigoals overlap, Correct Score is part-listed: dividing by the sum gave a 93% pick a 10% chance."""
    ev, con, rows = _game(client, app, arsenal)
    priced = store.load_picks(con, [ev["eventId"]], ["goals"])[ev["eventId"]]
    devig = poisson._devig_by_market(priced)
    for label in priced:
        if label.startswith(("Goal Bounds", "Multigoals", "Excluded Goals", "Correct Score")):
            assert label not in devig
    assert any(label.startswith("1X2") for label in devig)          # a real three-way market is still de-vigged


def test_no_edge_without_independent_evidence(client, app, arsenal):
    ev, con, rows = _game(client, app, arsenal)
    g = con.execute("SELECT * FROM events WHERE event_id=?", (ev["eventId"],)).fetchone()
    priced = store.load_picks(con, [ev["eventId"]], ["goals"])[ev["eventId"]]
    mr = reasoning.reason_match(priced, start_ms=g["start_ms"], event_id=ev["eventId"], tournament=g["tournament"])
    by = mr["by_label"]
    assert not [r for r in by.values() if r["verdict"] == "STRONG"]        # prices alone can't prove value
    assert max(r["reasoned_ev"] for r in by.values()) < 0.20
    assert all(abs(r["reasoned_prob"] - r["posted_prob"]) < 0.12 for r in by.values())
    for r in by.values():                                                  # a long shot is not lifted to 0.5%
        if r["posted_prob"] < 0.003:
            assert r["reasoned_prob"] < 0.005 and r["reasoned_ev"] < 0.10
    assert all(r["basis"] == "prices only" and "trace" in r for r in by.values())


def test_meaning_based_wording(client, app, arsenal):
    ev, con, rows = _game(client, app, arsenal)
    h, a = ev["homeTeamName"], ev["awayTeamName"]
    say = lambda start: next(words.say(r["label"], h, a, r) for r in rows if r["label"].startswith(start))
    assert say("Handicap: Home (0:1)") == f"{h} to win by 2 or more"
    assert say("Multigoals: 1-6") == "1 to 6 goals"
    assert say("Goal Bounds: 1-5+") == "1 goal or more"
    assert "stake back" in say("Asian Handicap: Away (+3.0)")
    done = sum(1 for r in rows if r["family"] == "goals" and words.say(r["label"], h, a, r) != r["label"])
    assert done >= 500                                                      # of 796 goal picks


def test_description_is_exact(client, app, arsenal):
    """The words describe exactly the scores the pick wins on."""
    ev, con, rows = _game(client, app, arsenal)
    for r in rows:
        if r["family"] != "goals" or r["cond"]:
            continue
        info = reasoning._mask_obj(r["label"], r)
        text = words.describe(info, "Home", "Away") if info else None
        if text and text.startswith("Home to win by 2 or more") and " in the " not in text:
            cells = {(h1 + h2, a1 + a2) for i, (h1, a1, h2, a2) in enumerate(markets._GRIDS["goals"]) if (info["win"] >> i) & 1}
            assert cells and all(h - a >= 2 for h, a in cells)


def test_gate_holds_back_what_should_not_go_out():
    now = 1_000_000_000_000
    ok = {"odds": 1.5, "prob": 0.7, "start_ms": now + 3_600_000}
    assert gate.check(ok, now, saved_at=now / 1000 - 3600, verdict="GOOD") is None
    assert gate.check({**ok, "odds": 1.0}, now) == "invalid"
    assert gate.check({**ok, "prob": None}, now) == "invalid"
    assert gate.check({**ok, "start_ms": now - 1}, now) == "started"
    assert gate.check(ok, now, saved_at=now / 1000 - 13 * 3600) == "stale"
    assert gate.check(ok, now, saved_at=now / 1000 - 11 * 3600) is None
    assert gate.check(ok, now, verdict="AVOID") == "verdict"
    assert gate.check(ok, now, readable=False) == "unreadable"
    assert "stale" not in gate.held_text({"verdict": 9}) and "odds too old" in gate.held_text({"stale": 2})


def test_ticked_picks_on_started_games_are_left_out(client, app, arsenal):
    ev = future(arsenal, hours=-3)                                          # kicked off three hours ago
    upload(client, json.dumps(make_league([ev])))
    con = connect(app.config["DB_PATH"])
    sel = {"eventId": ev["eventId"], "marketId": "1", "specifier": "", "outcomeId": "1"}
    kept, notes = gate.filter_ticked(con, [sel])
    assert kept == [] and "already started" in notes[0]["why"]
    res = client.post("/make", data={"sel": [json.dumps(sel)]})
    assert res.status_code == 400 and "already started" in res.get_json()["error"]


def test_gate_holds_games_starting_within_ten_minutes_and_prices_that_do_not_add_up():
    now = 1_700_000_000_000
    ok = {"odds": 1.5, "prob": 0.7, "start_ms": now + 3_600_000}
    assert gate.check({**ok, "start_ms": now + 5 * 60_000}, now) == "started"
    assert gate.check({**ok, "start_ms": now + 15 * 60_000}, now) is None
    assert gate.check({**ok, "odds": 2.0, "prob": 0.9}, now) == "invalid"            # 1.8 back on a 1.0 stake
    assert gate.check({**ok, "odds": 2.0, "prob": 0.48, "push": 0.10}, now) is None    # a refund counts: 0.96 + 0.10 is 1.06
    assert gate.check({**ok, "odds": 2.0, "prob": 0.5, "push": 0.2}, now) == "invalid"
