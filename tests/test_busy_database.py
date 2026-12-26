"""Pages must open while a fetch or a background review is saving."""
import json
import sqlite3
import time

import pytest

from app import _HideKey, store
from app.analysis import llm, record, today
from app.db import connect
from conftest import future, make_league, upload


@pytest.fixture
def loaded(client, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps({"bizCode": 10000, "data": ev}))
    return ev


PAGES = ("/quick?days=3", "/quick?days=3&sport=bb", "/leagues/", "/leagues/singles", "/leagues/?mode=screen", "/games/",
         "/basketball/singles", "/basketball/", "/build?picks=2&days=7", "/my-results", "/results/", "/codes", "/import/")


def test_choosing_picks_leaves_no_open_transaction(app, loaded):
    a, b = connect(app.config["DB_PATH"]), connect(app.config["DB_PATH"])
    now = int(time.time() * 1000)
    assert today.games_with_candidates(a, "fb", now, now + 7 * 86400000)
    assert not a.in_transaction
    store.put_blob(b, "x", "meta", {"someone else": "saved"})
    llm._ensure(a)
    store.put_blob(a, "y", "meta", {})                 # used to fail at once with "database is locked"


def test_an_id_list_does_not_save_the_callers_unfinished_work(app, loaded):
    con = connect(app.config["DB_PATH"])
    con.execute("INSERT INTO blobs VALUES('half','meta',0,0,'','1')")
    store._id_table(con, ["a"])
    con.rollback()
    assert store.get_blob(con, "half") is None


@pytest.mark.parametrize("url", PAGES)
def test_every_page_opens_while_something_else_keeps_saving(app, client, loaded, monkeypatch, url):
    """Another writer saves after every read of the page, the worst case for a page holding an old view."""
    path, seen = app.config["DB_PATH"], []
    other = connect(path)
    real = store.settings

    def settings(con):
        out = real(con)
        if not con.in_transaction:
            other.execute("INSERT OR REPLACE INTO blobs VALUES('noise','meta',?,0,'','1')", (len(seen),))
            other.commit()
        seen.append(con.in_transaction)
        return out
    monkeypatch.setattr(store, "settings", settings)
    r = client.get(url, follow_redirects=True)
    assert r.status_code == 200 and seen and not any(seen)


def test_a_busy_record_never_breaks_the_page(app, client, loaded):
    holder = connect(app.config["DB_PATH"])
    con = sqlite3.connect(app.config["DB_PATH"], timeout=0.1)
    con.row_factory = sqlite3.Row
    now = int(time.time() * 1000)
    cands = [c for _, cs in today.games_with_candidates(con, "fb", now, now + 7 * 86400000) for c in cs][:1]
    assert cands
    holder.execute("BEGIN IMMEDIATE")
    record.remember(con, cands, "fb", now)
    holder.rollback()
    record.remember(con, cands, "fb", now)
    assert con.execute("SELECT COUNT(*) FROM shown_picks").fetchone()[0] == 1


def test_a_busy_database_shows_a_wait_page_not_a_server_error(app, client, monkeypatch):
    app.config["PROPAGATE_EXCEPTIONS"] = False

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(today, "games_with_candidates", locked)
    r = client.get("/quick")
    assert r.status_code == 503 and "busy saving" in r.get_data(as_text=True)


def test_no_transaction_is_open_while_waiting_for_groq(app, client, loaded, monkeypatch):
    from app.routes import activity
    path = app.config["DB_PATH"]
    store.save_settings(connect(path), groq_key="test-key", groq_on=True)
    calls = []

    def fake(cfg, messages, **k):
        c = sqlite3.connect(path, timeout=0.2)         # anyone else must be able to save during the wait
        c.execute("INSERT OR REPLACE INTO blobs VALUES('during','meta',0,0,'','1')")
        c.commit()
        calls.append(1)
        raise llm.LLMError("Groq could not be reached")
    monkeypatch.setattr(llm, "_call", fake)
    now = int(time.time() * 1000)
    activity.warm(path, "fb", "safe", now, now + 7 * 86400000)
    assert calls


def test_the_stats_pass_is_hidden_in_the_terminal():
    line = _HideKey.pattern.sub(r"\1(hidden)", 'POST /bridge/import?job=1&srt=exp%3D1~hmac%3Dabc&k=zzz HTTP/1.1')
    assert "hmac" not in line and "zzz" not in line and "job=1" in line
