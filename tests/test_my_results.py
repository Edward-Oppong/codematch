"""My results: his picks one by one, and no dead page after a button (his screenshot, 30 Dec 2026: Method Not Allowed)."""
import time

import pytest

from app import store
from app.analysis import record
from app.db import connect
from conftest import future
from test_bet_types import _put

pytestmark = pytest.mark.strong


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def _shown(con, i, label, mid, spec, odesc, odds=1.4, prob=.7, hours=5, score=None):
    at = int(time.time() * 1000) - hours * 3600000
    con.execute("INSERT OR REPLACE INTO shown_picks(event_id, label, sport, home, away, start_ms, mid, spec, odesc, verdict, odds, prob, adjusted, shown_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"sr:match:{i}", label, "fb", f"Alpha{i}", f"Beta{i}", at, mid, spec, odesc, "GOOD", odds, prob, prob, 1))
    if score:
        con.execute("INSERT OR REPLACE INTO results VALUES(?,?,?,?,?,?)", (f"sr:match:{i}", *score, 1))
    con.commit()


def test_every_button_address_opens_a_page_instead_of_an_error(client, app):
    rules = [r for r in app.url_map.iter_rules() if "GET" not in r.methods and not r.arguments and not r.rule.startswith("/bridge/")]
    assert len(rules) > 30
    for r in rules:
        got = client.get(r.rule)
        assert got.status_code != 405, r.rule
        if got.status_code == 302:
            assert client.get(got.headers["Location"]).status_code in (200, 302), r.rule
    assert client.get("/my-results/bet").headers["Location"] == "/my-results"
    assert client.get("/bridge/done").status_code == 405 and client.post("/quick").status_code == 405


def test_a_recorded_bet_leaves_a_page_that_can_be_refreshed(client, con):
    store.save_code(con, "ABC123", [{"sel_key": "x", "event_id": "sr:match:9", "match": "A v B", "league": "x", "market": "1X2", "pick": "Home", "odds": 2.0, "start_ms": 1}])
    client.post("/my-results/limit", data={"limit": "5"})
    r = client.post("/my-results/bet", data={"code": "abc123", "stake": "7"})
    assert r.status_code == 302
    for _ in range(3):
        html = client.get(r.headers["Location"]).get_data(as_text=True)
        assert "Recorded 7 on ABC123" in html and "over your own limit" in html
    assert len(store.bets(con)) == 1
    assert "Choose a code" in client.post("/my-results/bet", data={}, follow_redirects=True).get_data(as_text=True)


def test_picks_are_listed_with_what_happened(client, con):
    _shown(con, 1, "1X2: Home", "1", "", "Home", 1.5, .7, score=(1, 0, 1, 1))
    _shown(con, 2, "Total: Over 2.5", "18", "total=2.5", "Over 2.5", 1.6, .6, score=(0, 0, 1, 0))
    _shown(con, 3, "1X2: Home", "1", "", "Home")
    _shown(con, 4, "Player Shots: X 1+", "775", "", "X 1+")
    _shown(con, 5, "1X2: Home", "1", "", "Home", hours=1)
    d = record.picks(con, int(time.time() * 1000))
    got = {r["event_id"][-1]: r["status"] for x in d for r in x["rows"]}
    assert got == {"1": "won", "2": "lost", "3": "pending", "4": "manual", "5": "playing"}
    assert sum(x["won"] for x in d) == 1 and sum(x["n"] for x in d) == 2
    html = client.get("/my-results?view=picks").get_data(as_text=True)
    assert "Your picks, one by one" in html and "2:1" in html and "No score yet" in html
    if len(d) == 1:
        assert "1 of 2 won" in html and "For every 100 played, 75 came back" in html


def test_he_marks_what_no_score_can_settle_and_can_undo_it(client, con):
    _shown(con, 4, "Player Shots: X 1+", "775", "", "X 1+", 1.3, .75)
    say = lambda s: client.post("/my-results/mark", data={"event": "sr:match:4", "label": "Player Shots: X 1+", "status": s})
    assert say("won").status_code == 302
    assert record.summary(con)[0]["all"]["won"] == 1 and sum(b["n"] for b in record.calibration(con)) == 1
    assert "Undo" in client.get("/my-results?view=picks").get_data(as_text=True)
    say("")
    assert record.summary(con)[0]["all"]["won"] == 0
    say("rubbish")
    client.post("/my-results/mark", data={"event": "nope", "label": "nope", "status": "won"})
    assert con.execute("SELECT COUNT(*) FROM shown_marks").fetchone()[0] == 0


def test_corner_picks_settle_from_the_counts(con):
    _shown(con, 6, "Corners - Over/Under: Over 4.5", "166", "total=4.5", "Over 4.5")
    con.execute("INSERT INTO match_counts VALUES('sr:match:6',2,4,1,4,0,0,1)")
    assert [s for _, s in record.outcomes(con)] == ["won"]


def test_every_kind_of_pick_is_kept(client, con, arsenal):
    for i in range(1, 9):
        _put(con, {**future(arsenal, 30), "homeTeamName": f"Alpha{i}", "awayTeamName": f"Beta{i}"}, i)
    n = client.get("/quick").get_data(as_text=True).count('<article class="pick')
    assert n == 8 and con.execute("SELECT COUNT(*) FROM shown_picks").fetchone()[0] == n
