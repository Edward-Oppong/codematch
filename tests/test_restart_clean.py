"""A fetch from an earlier run, or one that was reset or replaced, must not carry on."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

from app import store
from app.analysis import activity
from app.db import connect
from app.routes import bridge
from conftest import future

SB = {"Origin": "https://www.sportybet.com"}
URL = "https://www.sportybet.com/api/gh/factsCenter/x"


def _con(app):
    return connect(app.config["DB_PATH"])


def _send(client, con, job_id, ev):
    return client.post(f"/bridge/import?job={job_id}&k={bridge.key(con)}", headers=SB,
                       data=json.dumps({"bizCode": 10000, "data": ev})).get_json()


def _count(con):
    return con.execute("SELECT COUNT(*) FROM events").fetchone()[0]


def test_start_clean_drops_the_fetch_and_keeps_the_games(app, arsenal):
    con = _con(app)
    store.save_event(con, future(arsenal))
    bridge.make_job(con, "old", [{"url": URL}])
    store.put_blob(con, "sr_pending", "meta", {"urls": ["u"], "ts": int(time.time())})
    activity.start(con, "groq", "Reviewing")
    bridge.start_clean(app.config["DB_PATH"])
    con = _con(app)
    assert bridge._job(con) is None and store.get_blob(con, "sr_pending") is None
    assert not activity.running(con, "groq") and _count(con) == 1


def test_a_tab_left_open_is_ignored_after_a_reset(app, arsenal):
    c, con = app.test_client(), _con(app)
    old = bridge.make_job(con, "old", [{"url": URL}])["id"]
    bridge.clear_leftovers(con)
    r = _send(c, con, old, future(arsenal))
    assert r["stopped"] and r["add"] == []
    r = c.post(f"/bridge/done?job={old}&k={bridge.key(con)}&failed=0", headers=SB).get_json()
    assert "stopped" in r["summary"]
    con = _con(app)
    assert bridge._job(con) is None and _count(con) == 0


def test_an_old_tab_cannot_replace_a_newer_fetch(app, arsenal):
    c, con = app.test_client(), _con(app)
    old = bridge.make_job(con, "old", [{"url": URL}])["id"]
    new = bridge.make_job(con, "new", [{"url": URL}])["id"]
    _send(c, con, old, future(arsenal))
    c.post(f"/bridge/done?job={old}&k={bridge.key(con)}&failed=0", headers=SB)
    j = bridge._job(_con(app))
    assert j["id"] == new and j["status"] == "waiting"
    r = _send(c, con, new, future(arsenal))
    assert "stopped" not in r and _count(_con(app)) == 1


def test_reset_while_an_answer_is_being_saved(app, arsenal, monkeypatch):
    c, con = app.test_client(), _con(app)
    old = bridge.make_job(con, "old", [{"url": URL}])["id"]
    real = bridge.importer.import_text

    def slow(con2, text):
        out = real(con2, text)
        bridge.clear_leftovers(con2)
        return out
    monkeypatch.setattr(bridge.importer, "import_text", slow)
    r = _send(c, con, old, future(arsenal))
    assert r["stopped"] and r["add"] == [] and bridge._job(_con(app)) is None


def _start(db, port):
    env = {**os.environ, "CODEMATCH_DB": db, "CODEMATCH_PORT": str(port)}
    env.pop("CODEMATCH_OPEN", None)
    return subprocess.Popen([sys.executable, "run.py"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_really_restarting_the_app_clears_it_but_a_second_copy_does_not(tmp_path):
    db = str(tmp_path / "t.db")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    con = connect(db)
    bridge.make_job(con, "last run", [{"url": URL}])
    p = _start(db, port)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
                break
            except OSError:
                time.sleep(0.2)
        assert bridge._job(con) is None
        now = bridge.make_job(con, "this run", [{"url": URL}])["id"]
        assert _start(db, port).wait(timeout=30) != 0          # the port is taken, so the second copy gives up
        assert bridge._job(con)["id"] == now
    finally:
        p.terminate()
        p.wait(timeout=10)
