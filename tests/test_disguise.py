"""Two picks on one game that are the same bet in disguise: one is kept, by the picks' own numbers."""
import json

from app.analysis import disguise
from app.db import connect


def _insert(con, eid, label, mid, spec, oid, odesc, odds, prob, ret):
    con.execute("INSERT INTO picks(event_id, family, label, odds, prob, ret, push, cond, mid, spec, oid, odesc) "
                "VALUES(?,?,?,?,?,?,0,0,?,?,?,?)", (eid, "goals", label, odds, prob, ret, mid, spec, oid, odesc))


def _sel(eid, mid, spec, oid):
    return {"eventId": eid, "marketId": mid, "specifier": spec, "outcomeId": oid}


def test_nested_picks_keep_the_better_return(app):
    con = connect(app.config["DB_PATH"])
    con.execute("INSERT INTO events(event_id, home, away) VALUES('sr:match:9','Ajax','PSV')")
    _insert(con, "sr:match:9", "Over/Under: Over 1.5", "18", "total=1.5", "12", "Over 1.5", 1.30, 0.74, 0.96)
    _insert(con, "sr:match:9", "Over/Under: Over 2.5", "18", "total=2.5", "12", "Over 2.5", 1.95, 0.49, 0.955)
    con.commit()
    sels = [_sel("sr:match:9", "18", "total=1.5", "12"), _sel("sr:match:9", "18", "total=2.5", "12")]
    kept, notes = disguise.weigh(con, sels, "safe")
    assert kept == [sels[0]] and len(notes) == 1 and notes[0]["kind"] == "nested"
    kept, notes = disguise.weigh(con, sels, "pays")
    assert kept == [sels[1]]            # returns are within the tie band, so 'pays' keeps the higher price


def test_clear_value_gap_beats_the_mode(app):
    con = connect(app.config["DB_PATH"])
    con.execute("INSERT INTO events(event_id, home, away) VALUES('sr:match:8','A','B')")
    _insert(con, "sr:match:8", "Over/Under: Over 1.5", "18", "total=1.5", "12", "Over 1.5", 1.20, 0.75, 0.90)
    _insert(con, "sr:match:8", "Over/Under: Over 2.5", "18", "total=2.5", "12", "Over 2.5", 2.10, 0.50, 1.05)
    con.commit()
    sels = [_sel("sr:match:8", "18", "total=1.5", "12"), _sel("sr:match:8", "18", "total=2.5", "12")]
    kept, _ = disguise.weigh(con, sels, "safe")
    assert kept == [sels[1]]


def test_unrelated_and_unknown_picks_are_untouched(app):
    con = connect(app.config["DB_PATH"])
    sels = [_sel("sr:match:1", "1", "", "1"), _sel("sr:match:2", "1", "", "2")]
    assert disguise.weigh(con, sels, "safe") == (sels, [])


def test_make_and_weigh_routes_report_the_choice(client, app):
    con = connect(app.config["DB_PATH"])
    con.execute("INSERT INTO events(event_id, home, away) VALUES('sr:match:7','A','B')")
    _insert(con, "sr:match:7", "Over/Under: Over 1.5", "18", "total=1.5", "12", "Over 1.5", 1.30, 0.74, 0.96)
    _insert(con, "sr:match:7", "Over/Under: Over 2.5", "18", "total=2.5", "12", "Over 2.5", 1.95, 0.49, 0.955)
    con.commit()
    data = {"sel": [json.dumps(_sel("sr:match:7", "18", "total=1.5", "12")),
                    json.dumps(_sel("sr:match:7", "18", "total=2.5", "12"))]}
    j = client.post("/weigh", data=data).get_json()
    assert j["kept"] == 1 and "only one is needed" in j["notes"][0]
    made = client.post("/make", data=data).get_json()
    assert made["notes"] and made["n"] >= 1
