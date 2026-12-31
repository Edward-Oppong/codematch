"""The rules of the quantitative note, applied to picks from the odds alone."""
import json
import re
import time

import pytest

from app import store
from app.analysis import choice, record, today
from app.db import connect
from conftest import future, upload
from werkzeug.datastructures import MultiDict


@pytest.fixture
def con(client, app, arsenal):
    for i in range(3):
        ev = future(arsenal, 2 + i)
        ev.update(eventId=f"sr:match:90{i}", homeTeamName=f"Home{i}", awayTeamName=f"Away{i}")
        upload(client, json.dumps({"bizCode": 10000, "data": ev}))
    return connect(app.config["DB_PATH"])


def _games(con):
    now = int(time.time() * 1000)
    return today.games_with_candidates(con, "fb", now, now + 3 * 86400000, families=choice.FAMILIES["fb"])


def test_from_odds_alone_no_chance_is_above_what_sportybet_states(con):
    for _, cands in _games(con):
        assert all(c["adjusted"] <= c["prob"] + 1e-9 for c in cands)
        assert all(today._ev(c) < 0 for c in cands)              # with the margin in the price, every bet costs something


def test_the_cost_of_a_combination_is_the_margins_multiplied(client, con):
    html = client.get("/quick?f=1&goal=4").get_data(as_text=True)
    m = re.search(r"this costs about <b>(\d+)</b> for every 100 staked(?:, against (\d+) if)?", html)
    ticks = re.findall(r"<article.*?</article>", html, re.S)
    keep = 1
    for t in ticks:
        if " checked" in t:
            odds, prob = (float(re.search(rf'data-{k}="([\d.]+)"', t).group(1)) for k in ("odds", "prob"))
            keep *= odds * prob
    assert m and abs(int(m.group(1)) - 100 * (1 - keep)) <= 1
    assert m.group(2) and int(m.group(2)) < int(m.group(1))


def _shown(con, i, odds=2.0, verdict="STRONG", start_in=-3600, shown=-86400):
    now = int(time.time())
    con.execute("INSERT INTO shown_picks(event_id, label, sport, home, away, start_ms, mid, spec, odesc, verdict, odds, prob, adjusted, shown_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"e{i}", "1X2: Home", "fb", "A", "B", (now + start_in) * 1000, "1", "", "Home", verdict, odds, .5, .5, now + shown))


def _price(con, i, odds, prob, at):
    con.execute("INSERT INTO history VALUES(?,?,?,?,?,?)", (f"e{i}", "goals", "1X2: Home", odds, prob, int(time.time()) + at))


def test_only_prices_taken_near_kick_off_are_closing_prices(app):
    con = connect(app.config["DB_PATH"])
    _shown(con, 1); _price(con, 1, 2.0, .48, -86400)                               # never looked at again
    _shown(con, 2); _price(con, 2, 1.8, .53, -3600 - 1800)                          # half an hour before kick-off
    _shown(con, 3); _price(con, 3, 2.0, .48, -86400); _price(con, 3, 9.0, .10, -60)  # only an in play price later
    con.commit()
    s = record.clv_summary(con)
    assert s["n_shown"] == 3 and s["n_tracked"] == 1 and s["avg_clv_pct"] == pytest.approx(11.11, abs=.01)
    assert s["avg_value_pct"] == pytest.approx(6.0, abs=.01)                          # 2.00 taken, true chance 53%


def test_unchanged_odds_fetched_near_kick_off_count_as_checked(con):
    now = int(time.time())
    eid = "sr:match:900"
    row = con.execute("SELECT label, odds, prob FROM history WHERE event_id=? LIMIT 1", (eid,)).fetchone()
    con.execute("UPDATE events SET saved_at=? WHERE event_id=?", (now, eid))
    con.execute("UPDATE history SET ts=? WHERE event_id=?", (now - 90000, eid))
    con.execute("INSERT OR REPLACE INTO shown_picks(event_id, label, sport, home, away, start_ms, mid, spec, odesc, verdict, odds, prob, adjusted, shown_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, row["label"], "fb", "A", "B", (now + 3600) * 1000, "1", "", "x", "GOOD", row["odds"], row["prob"], row["prob"], now - 80000))
    con.commit()
    s = record.clv_summary(con)
    assert s["n_tracked"] == 1 and s["avg_clv_pct"] == 0


def test_a_lucky_run_is_not_proof_but_beating_the_close_is(app):
    con = connect(app.config["DB_PATH"])
    for i in range(120):                                    # 64 of 120 won at 2.00: more than half, but luck does that often
        _shown(con, i)
        con.execute("INSERT INTO results VALUES(?,?,0,0,0,0)", (f"e{i}", 1 if i < 64 else 0))
    con.commit()
    p = record.proof(con)
    assert p["results"] == 120 and 0 < p["result_t"] < 2.33 and not p["ok"]
    for i in range(60):
        _price(con, i, 1.85, .52 + (i % 5) / 100, -5000)     # the closing chance says 2.00 was a good price
    con.commit()
    p = record.proof(con)
    assert p["closes"] == 60 and p["close_t"] > 2.33 and p["ok"]


def test_beating_the_close_by_less_than_the_margin_is_no_proof(app):
    con = connect(app.config["DB_PATH"])
    for i in range(80):
        _shown(con, i)
        _price(con, i, 1.95, .49 - (i % 3) / 1000, -5000)     # our odds were better, yet still a losing bet
    con.commit()
    assert record.clv_summary(con)["beat"] == 80 and not record.proof(con)["ok"]


def test_the_page_offers_to_record_closing_prices(client, con):
    client.get("/quick")
    assert "Record closing prices" not in client.get("/my-results?view=picks").get_data(as_text=True)      # just fetched, nothing to do
    con.execute("UPDATE events SET saved_at=saved_at-3000")
    con.commit()
    html = client.get("/my-results?view=picks").get_data(as_text=True)
    assert "Record closing prices" not in client.get("/quick").get_data(as_text=True) and "Record closing prices (2)" in html                   # the games in 2 and 3 hours; the one in 4 is too early
    assert "No closing prices yet" in client.get("/my-results?view=picks").get_data(as_text=True)
