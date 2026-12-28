"""The 'Fetch only leagues with games in the next 2 days' button, from the press to the games being saved."""
import json
import time

from app import store
from app.db import connect
from app.routes import bridge
from conftest import future, make_league
from test_selection_tools import _directory

SB = {"Origin": "https://www.sportybet.com"}
DAY = 86400


def _con(app):
    return connect(app.config["DB_PATH"])


def _save(con, ev, tid, hours, saved_ago=0, n=1):
    e = future(ev, hours)
    e["eventId"] = f"sr:match:{tid}{n}"
    store.save_event(con, e, league={"id": f"sr:tournament:{tid}", "name": f"L{tid}", "category": "X"})
    con.execute("UPDATE events SET saved_at=?, tournament_id=? WHERE event_id=?",
                (int(time.time()) - saved_ago, f"sr:tournament:{tid}", e["eventId"]))
    con.commit()


def _press(client, days="2"):
    r = client.post("/leagues/queue-soon", data={"days": days}, headers={"Origin": "http://localhost"})
    return r.status_code, r.get_json()


def _asked(con):
    return {json.loads(r["body"])[0]["tournamentId"][0][0].split(":")[-1] for r in bridge._job(con)["requests"] if r.get("body")}


def test_old_saved_games_are_checked_again_instead_of_refused(client, app, arsenal):
    con = _con(app)
    _save(con, arsenal, 1, hours=-72, saved_ago=5 * DAY)          # every saved game has been played
    code, body = _press(client)
    assert code == 200, body
    assert _asked(con) == {"1"} and "out of date" in body["notes"][0]


def test_only_the_right_leagues_are_asked(client, app, arsenal):
    con = _con(app)
    _save(con, arsenal, 1, hours=20)                              # plays soon
    _save(con, arsenal, 2, hours=24 * 6)                          # just saved, plays later: skip
    _save(con, arsenal, 3, hours=-30, saved_ago=3600)             # just saved, nothing soon: skip
    _save(con, arsenal, 4, hours=24 * 6, saved_ago=DAY)           # its next round is known to be later: skip
    _save(con, arsenal, 5, hours=-30, saved_ago=2 * DAY)          # out of date: check
    code, body = _press(client)
    assert code == 200 and _asked(con) == {"1", "5"}


def test_up_to_date_leagues_with_nothing_soon_say_so(client, app, arsenal):
    _save(_con(app), arsenal, 2, hours=24 * 6)
    code, body = _press(client)
    assert code == 400 and "up to date" in body["error"] and "the next is" in body["error"]


def test_many_old_leagues_are_taken_in_turns(client, app, arsenal):
    con = _con(app)
    for i in range(100, 170):
        _save(con, arsenal, i, hours=-72, saved_ago=5 * DAY)
    _, body = _press(client)
    first = _asked(con)
    assert len(first) == 60 and any("10 are left" in n for n in body["notes"])
    _press(client)
    assert {str(i) for i in range(100, 170)} - first <= _asked(con)


def test_the_whole_trip_from_an_empty_app(client, app, arsenal):
    """Press, click the bookmark, league list, top leagues, games saved, then on to the Games page."""
    con = _con(app)
    store.save_settings(con, pick_all=True)
    code, body = _press(client)
    assert code == 200
    k = bridge.key(con)
    job = client.get(f"/bridge/job?v=9&k={k}", headers=SB).get_json()
    assert job["id"] == body["id"] and "popularAndSportList" in job["requests"][0]["url"]
    send = lambda obj: client.post(f"/bridge/import?job={job['id']}&k={k}", headers=SB, data=json.dumps(obj)).get_json()
    add = [q for q in send(_directory(("sr:tournament:17", "Premier League")))["add"] if not q.get("sr_gismo")]
    assert len(add) == 1 and "sr:tournament:17" in add[0]["body"]
    more = send(make_league([future(arsenal, 20)]))
    assert more["ok"] and "factsCenter/event?" in more["add"][0]["url"]            # then every market of its games
    client.post(f"/bridge/done?job={job['id']}&k={k}&failed=0", headers=SB)
    s = client.get(f"/bridge/status?job={job['id']}").get_json()
    assert s["status"] == "done" and s["redirect_to"] == "/quick?step=3"
    assert "Arsenal" in client.get("/games/").get_data(as_text=True)
    assert _press(client)[0] == 200                               # and the next press finds that league
    assert _asked(con) == {"17"}
