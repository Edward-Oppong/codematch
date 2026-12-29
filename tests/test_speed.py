"""The app stays quick when many games are saved (Eddie, 29 Dec 2026: it ran slow after a fetch)."""
import json

import pytest

from app import db, store
from app.analysis import bet_types, ranking, words
from app.db import connect
from conftest import future
from test_bet_types import _find, _put

pytestmark = pytest.mark.strong


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


def test_a_game_is_kept_squeezed_and_read_back_whole(con, arsenal):
    ev = future(arsenal, 30)
    _put(con, ev, 1)
    kind, size = con.execute("SELECT typeof(body), length(body) FROM events").fetchone()
    got = store.get_event(con, "sr:match:1")[0]
    assert kind == "blob" and size < len(json.dumps(got)) / 5 and len(got["markets"]) == len(ev["markets"])
    assert store.list_events(con, with_body=True)[0]["ev"]["eventId"] == "sr:match:1"


def test_games_of_an_older_version_still_open_and_are_squeezed(app, con, arsenal):
    _put(con, future(arsenal, 30), 1)
    text = db.unpack(con.execute("SELECT body FROM events").fetchone()[0])
    con.execute("UPDATE events SET body=?", (text,))
    con.commit()
    assert store.get_event(con, "sr:match:1")[0]["eventId"] == "sr:match:1"
    assert db.squeeze(app.config["DB_PATH"]) == 1 and db.squeeze(app.config["DB_PATH"]) == 0
    assert db.unpack(con.execute("SELECT body FROM events").fetchone()[0]) == text


def test_reading_fewer_bets_finds_the_same_picks(con, arsenal, monkeypatch):
    _put(con, future(arsenal, 30), 1)
    for f in ({"minp": 60.0}, {"minp": 30.0, "lo": 1.5, "hi": 3.0}, {"minp": 80.0}):
        few = _find(con, **f)
        whole = bet_types.load
        monkeypatch.setattr(bet_types, "load", lambda con, ids, near=None: whole(con, ids))
        every = _find(con, **f)
        monkeypatch.setattr(bet_types, "load", whole)
        assert len(few[0][1]) < len(every[0][1])
        from app.analysis import choice
        want = {**choice.parse({}, None, "fb"), **f}
        plans = [[[c["label"] for c in o] for _, o in ranking.plan(x, "cost", want)[0]] for x in (few, every)]
        assert plans[0] == plans[1] and plans[0]


def test_words_are_worked_out_once():
    words._describe.cache_clear()
    from app.analysis import markets
    info = markets.leg_info("18", "total=2.5", "Over 2.5", ("A", "B"))
    assert words.describe(info, "A", "B") == words.describe(info, "A", "B") and words._describe.cache_info().hits == 1
    assert words.describe(None) is None
