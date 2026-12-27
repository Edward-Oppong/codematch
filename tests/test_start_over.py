"""Start over: the whole database is emptied, settings stay, and it can be undone."""
import glob
import json
import os
import time

from app import store
from app.analysis import activity, llm
from app.db import connect
from app.routes import bridge
from conftest import future, make_league, upload

KEPT = {"bets", "codes", "selections", "blobs"}


def _con(app):
    return connect(app.config["DB_PATH"])


def _tables(con):
    return [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]


def _fill(client, app, arsenal):
    """One row in every table the app has, plus settings, a real game, a bet and a waiting fetch."""
    upload(client, json.dumps(make_league([future(arsenal)])))
    con = _con(app)
    llm._ensure(con)
    activity.start(con, "groq", "x")
    for t in _tables(con):
        if t in ("blobs", "activity"):
            continue
        cols = con.execute(f'PRAGMA table_info("{t}")').fetchall()
        con.execute(f'INSERT INTO "{t}" VALUES({",".join("?" * len(cols))})',
                    ["PAID" if c["name"] == "code" else "1" if "TEXT" in (c["type"] or "") else 1 for c in cols])
    con.execute("INSERT INTO codes(code) VALUES('OTHER')")
    con.commit()
    store.save_settings(con, groq_key="test-key", or_key="or-test", bridge_key="bk", bankroll=500, groq_pause_until=9e9, last_cover=[1, 2])
    store.put_blob(con, "sr_match:1", "meta", {})
    store.put_blob(con, "directory", "directory", {})
    bridge.make_job(con, "old", [{"url": "https://www.sportybet.com/api/gh/factsCenter/x"}])
    return con


def _press(client, **extra):
    return client.post("/import/clear", data={"what": "everything", **extra}).get_data(as_text=True)


def test_every_table_is_emptied_and_settings_stay(client, app, arsenal):
    con = _fill(client, app, arsenal)
    html = _press(client, bets_too="1")
    assert "Started over" in html and "Undo the last start over" in html
    con = _con(app)
    left = {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in _tables(con) if t != "blobs"}
    assert not {t: n for t, n in left.items() if n}
    assert {r[0] for r in con.execute("SELECT key FROM blobs")} <= {"settings", "history_pruned", "fix_team_numbers"}
    s = store.settings(con)
    assert s["groq_key"] == "test-key" and s["or_key"] == "or-test" and s["bridge_key"] == "bk" and s["bankroll"] == 500
    assert "groq_pause_until" not in s and "last_cover" not in s


def test_bets_keep_what_settles_them(client, app, arsenal):
    _fill(client, app, arsenal)
    assert "Your recorded bets are kept" in _press(client)
    con = _con(app)
    one = lambda t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    assert [r[0] for r in con.execute("SELECT code FROM codes")] == ["PAID"]
    assert one("bets") == one("selections") == one("results") == one("leg_results") == 1
    assert one("events") == one("team_form_cache") == one("shown_picks") == one("llm_cache") == 0


def test_undo_brings_it_back_without_the_old_fetch(client, app, arsenal):
    con = _fill(client, app, arsenal)
    n = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    _press(client, bets_too="1")
    store.save_settings(_con(app), groq_key="newer-key")
    html = client.post("/import/undo-start-over").get_data(as_text=True)
    con = _con(app)
    assert "Undone" in html and con.execute("SELECT COUNT(*) FROM events").fetchone()[0] == n
    assert con.execute("SELECT COUNT(*) FROM bets").fetchone()[0] == 1
    assert store.settings(con)["groq_key"] == "newer-key" and bridge._job(con) is None


def test_pressing_twice_keeps_the_useful_backup_and_only_three_are_kept(client, app, arsenal):
    folder = os.path.join(os.path.dirname(app.config["DB_PATH"]), "backups")
    _fill(client, app, arsenal)
    _press(client, bets_too="1")
    _press(client, bets_too="1")
    files = glob.glob(os.path.join(folder, "*"))
    assert len(files) == 1
    for i in range(5):
        open(os.path.join(folder, f"before-start-over-2020010{i}-000000.db"), "w").close()
    upload(client, json.dumps(make_league([future(arsenal)])))
    time.sleep(1.1)
    _press(client)
    left = sorted(os.listdir(folder))
    assert len(left) == 3 and os.path.basename(files[0]) in left


def test_nothing_is_deleted_when_the_backup_fails(client, app, arsenal, monkeypatch):
    from app.routes import imports
    upload(client, json.dumps(make_league([future(arsenal)])))

    def full(*a):
        raise OSError("disk full")
    monkeypatch.setattr(imports, "_backup_before_start_over", full)
    assert "Nothing was deleted" in _press(client)
    assert _con(app).execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_every_page_opens_on_an_emptied_app_and_it_can_fetch_again(client, app, arsenal):
    _fill(client, app, arsenal)
    _press(client, bets_too="1")
    store.save_settings(_con(app), groq_on=False)
    for u in ("/quick", "/check", "/build", "/my-results", "/results/", "/games/", "/leagues/", "/leagues/singles", "/basketball/singles",
              "/codes", "/import/", "/models/", "/activity"):
        assert client.get(u, follow_redirects=True).status_code == 200, u
    assert client.post("/leagues/queue-soon", data={"days": "2"}, headers={"Origin": "http://localhost"}).status_code == 200


def test_the_way_to_it_is_on_every_page(client):
    assert "#start-over" in client.get("/quick").get_data(as_text=True)
    assert 'id="start-over"' in client.get("/import/").get_data(as_text=True)
