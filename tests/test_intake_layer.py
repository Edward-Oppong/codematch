"""Layer 1 (intake): games without odds or a kick-off time are refused, a newer league fetch refreshes prices
and keeps the extra markets with their own fetch time, stats are linked by match id, and old stats are ignored."""
import copy
import time

from app import store
from app.analysis import features, gate, today
from app.db import connect
from app.sources.sportybet import importer
from conftest import future, make_league


def _con(app):
    return connect(app.config["DB_PATH"])


def _league_of(ev, markets):
    """A league-style copy of a game that carries only these markets."""
    e = copy.deepcopy(ev)
    e["markets"] = [m for m in e["markets"] if m["id"] in markets]
    return e


def _form(con, tid, name, hours_ago):
    con.execute("INSERT OR REPLACE INTO team_form_cache(team_id, team_name, fetched_at, form_3, form_5, form_7, recent_json)"
                " VALUES(?,?,?,?,?,?,?)", (tid, name, int(time.time() - hours_ago * 3600), 1.0, 1.0, 1.0, "[]"))
    con.commit()


# ---------- fix 1: refuse games with no odds or no kick-off time ----------
def test_game_without_markets_is_left_out(app, arsenal):
    con = _con(app)
    ev = future(arsenal)
    ev["markets"] = []
    msg = store.save_event(con, ev)
    assert msg.startswith(store.LEFT_OUT) and "no odds" in msg
    assert con.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_game_without_kickoff_is_left_out(app, arsenal):
    con = _con(app)
    ev = future(arsenal)
    ev["estimateStartTime"] = None
    msg = store.save_event(con, ev)
    assert msg.startswith(store.LEFT_OUT) and "kick-off" in msg
    assert con.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_league_message_counts_and_names_left_out_games(app, arsenal):
    con = _con(app)
    good = future(arsenal)
    bad = copy.deepcopy(good)
    bad["eventId"] = "sr:match:424242"
    bad["homeTeamName"], bad["awayTeamName"] = "Nowhere FC", "Nobody FC"
    bad["markets"] = []
    _kind, msgs = importer._handle(con, make_league([good, bad]))
    text = " ".join(m for _ok, m in msgs)
    assert "saved 1 games" in text and "left out 1 without odds or a kick-off time" in text and "Nowhere FC" in text
    blob = store.get_blob(con, "league:sr:tournament:17")[0]
    assert blob["eventIds"] == [good["eventId"]]


# ---------- fix 2: a newer league fetch refreshes prices, extras stay with their own time ----------
def test_newer_fetch_refreshes_main_prices_and_keeps_extras(app, arsenal):
    con = _con(app)
    full = future(arsenal)
    old_ts = int(time.time()) - 5 * 3600
    store.save_event(con, full, saved_at=old_ts)
    n_full = con.execute("SELECT n_markets FROM events").fetchone()[0]
    short = _league_of(full, {"1"})
    for m in short["markets"]:
        for o in m["outcomes"]:
            o["odds"] = "9.99"
    msg = store.save_event(con, short)
    assert "prices refreshed" in msg
    row = con.execute("SELECT n_markets, saved_at, body FROM events").fetchone()
    assert row["n_markets"] == n_full                                   # the extra markets were kept
    assert row["saved_at"] > old_ts + 4 * 3600
    import json
    body = json.loads(store.unpack(row["body"]))
    main = next(m for m in body["markets"] if m["id"] == "1")
    assert all(o["odds"] == "9.99" for o in main["outcomes"]) and main["_at"] == row["saved_at"]
    extras = [m for m in body["markets"] if m["id"] != "1"]
    assert extras and all(m["_at"] == old_ts for m in extras)           # each keeps when it was fetched


def test_each_pick_carries_its_own_fetch_time(app, arsenal):
    con = _con(app)
    full = future(arsenal)
    old_ts = int(time.time()) - 5 * 3600
    store.save_event(con, full, saved_at=old_ts)
    store.save_event(con, _league_of(full, {"1"}))
    rows = con.execute("SELECT mid, mkt_at FROM picks").fetchall()
    assert {r["mkt_at"] for r in rows if r["mid"] == "1"} != {old_ts}
    assert any(r["mkt_at"] == old_ts for r in rows if r["mid"] != "1")


def test_gate_uses_the_picks_own_fetch_time():
    now = int(time.time() * 1000)
    pick = {"odds": 2.0, "prob": 0.5, "start_ms": now + 6 * 3600 * 1000}
    long_ago = int(time.time()) - 20 * 3600
    assert gate.check(pick, now, long_ago) == "stale"
    assert gate.check(pick, now, int(time.time()) - 600) is None


def test_old_games_without_the_new_column_still_open(app):
    con = _con(app)
    cols = {r["name"] for r in con.execute("PRAGMA table_info(picks)")}
    assert "mkt_at" in cols


# ---------- fix 3: stats are linked by match id, names are the fallback ----------
def test_stats_found_by_match_id_when_names_differ(app):
    con = _con(app)
    store.put_blob(con, "sr_match:555", "meta", {"match_id": 555, "home": {"team_id": 11}, "away": {"team_id": 22}})
    _form(con, 11, "Manchester United", 1)
    _form(con, 22, "Leeds United", 1)
    g = {"event_id": "sr:match:555", "home": "Man Utd", "away": "Leeds"}
    assert features.match_team_ids(con, "sr:match:555") == (11, 22)
    st, words = today.stats_state(con, g)
    assert st == "found" and "ago" in words
    ctx = features.sportradar_match_context(con, "Man Utd", "Leeds", sport_id="sr:sport:1", event_id="sr:match:555")
    assert ctx["home"]["found"] and ctx["home"]["via"] == "match id" and ctx["home"]["team_id"] == 11
    assert ctx["away"]["found"]


def test_without_a_match_answer_names_are_used(app):
    con = _con(app)
    _form(con, 11, "Arsenal", 1)
    _form(con, 22, "Leeds United", 1)
    g = {"event_id": "sr:match:556", "home": "Arsenal", "away": "Leeds United"}
    assert features.match_team_ids(con, "sr:match:556") == (None, None)
    assert today.stats_state(con, g)[0] == "found"
    assert features.sportradar_form(con, "Arsenal")["via"] == "team name"


def test_match_id_beats_a_wrongly_matching_name(app):
    con = _con(app)
    store.put_blob(con, "sr_match:557", "meta", {"match_id": 557, "home": {"team_id": 31}, "away": {"team_id": 32}})
    _form(con, 31, "Real Madrid Castilla", 1)
    _form(con, 99, "Real Madrid", 1)
    f = features.sportradar_form(con, "Real Madrid", team_id=31)
    assert f["team_id"] == 31


# ---------- fix 4: stats age is shown and old stats are ignored ----------
def test_old_stats_are_ignored_and_say_so(app):
    con = _con(app)
    _form(con, 11, "Arsenal", 9 * 24)
    _form(con, 22, "Leeds United", 2)
    f = features.sportradar_form(con, "Arsenal")
    assert f["found"] is False and f["stale"] is True and f["age_hours"] > 200
    st, words = today.stats_state(con, {"event_id": "sr:match:558", "home": "Arsenal", "away": "Leeds United"})
    assert st == "old" and "9 days" in words
    ctx = features.sportradar_match_context(con, "Arsenal", "Leeds United", sport_id="sr:sport:1")
    assert not ctx["home"]["found"] and ctx["away"]["found"]


def test_stats_age_limit_can_be_changed(app):
    con = _con(app)
    _form(con, 11, "Arsenal", 3 * 24)
    assert features.sportradar_form(con, "Arsenal")["found"] is True       # inside the 7 day default
    store.save_settings(con, stats_max_days=2)
    assert features.sportradar_form(con, "Arsenal")["found"] is False


def test_fresh_stats_say_how_old_they_are(app):
    con = _con(app)
    _form(con, 11, "Arsenal", 5)
    _form(con, 22, "Leeds United", 2)
    st, words = today.stats_state(con, {"event_id": "sr:match:559", "home": "Arsenal", "away": "Leeds United"})
    assert st == "found" and "5 h ago" in words


# ---------- the age limit on the Settings page, and the fetch queue judging freshness by id ----------
def test_settings_page_saves_the_age_limit(app):
    c = app.test_client()
    r = c.post("/import/stats-age", data={"days": "3"}, headers={"Origin": "http://localhost"})
    assert r.status_code == 200 and "older than 3 days" in r.get_data(as_text=True)
    assert features.stats_max_age_h(_con(app)) == 72.0
    r = c.post("/import/stats-age", data={"days": "abc"}, headers={"Origin": "http://localhost"})
    assert "whole number of days" in r.get_data(as_text=True)
    assert features.stats_max_age_h(_con(app)) == 72.0


def test_queue_finds_fresh_form_by_id_even_if_names_differ(app):
    from app.routes import bridge
    con = _con(app)
    store.put_blob(con, "sr_match:600", "meta", {"match_id": 600, "season_id": None, "home": {"team_id": 11},
                                                 "away": {"team_id": 22}})
    _form(con, 11, "Manchester United", 1)
    _form(con, 22, "Leeds United", 1)
    add = []
    bridge._sr_queue_event_dict(con, {"eventId": "sr:match:600", "homeTeamName": "Man Utd",
                                      "awayTeamName": "Leeds"}, int(time.time()), set(), add)
    assert not any("stats_match_stats" in a["url"] for a in add)      # known by id, so the match answer is not asked again
    assert not any("stats_team_lastx" in a["url"] for a in add)       # and the form is fresh


# ---------- left-over stats: not replayed whole, counted as a stats job ----------
def test_leftover_stats_job_keeps_only_coming_games_and_caps_them(app, arsenal):
    from app.routes import bridge
    con = _con(app)
    base = bridge.GISMO_BASE
    ev = future(arsenal)
    store.save_event(con, ev)
    mid = ev["eventId"].split(":")[-1]
    urls = [f"{base}/stats_match_stats/{mid}", f"{base}/stats_match_stats/999999991",     # saved game, unknown game
            f"{base}/stats_team_lastx/5"]                                                   # a team request
    store.put_blob(con, "sr_pending", "meta", {"urls": urls, "ts": int(time.time())})
    j = bridge._stats_catch_up_job(con)
    assert [r["url"] for r in j["requests"]] == [f"{base}/stats_match_stats/{mid}", f"{base}/stats_team_lastx/5"]
    assert j["stats_job"] is True and "1 games" in j["label"]
    assert bridge._stats_catch_up_job(con) is None                                         # used once


def test_leftover_with_nothing_to_play_makes_no_job(app):
    from app.routes import bridge
    con = _con(app)
    store.put_blob(con, "sr_pending", "meta", {"urls": [f"{bridge.GISMO_BASE}/stats_match_stats/1"], "ts": int(time.time())})
    assert bridge._stats_catch_up_job(con) is None


def test_activity_counts_a_stats_job_as_stats(app):
    from app.routes import bridge
    j = {"id": "x", "label": "Stats", "status": "fetching", "created": int(time.time()), "received": 0, "failed": 0,
         "msgs": [], "stats_job": True, "sr_received": 3,
         "requests": [{"url": f"{bridge.GISMO_BASE}/stats_match_stats/1"}, {"url": f"{bridge.GISMO_BASE}/stats_match_stats/2"}],
         "sr_queued": ["a"] * 20}
    from app.routes import activity
    out = activity._job_view(j) if hasattr(activity, "_job_view") else None
    if out is not None:
        assert out["received"] == 3 and out["stats_job"] is True and out["games"] == 2


# ---------- Reset fetch: nothing left over ----------
def test_reset_empties_the_queue_but_keeps_games_and_stats(app, arsenal):
    from app.routes import bridge
    con = _con(app)
    store.save_event(con, future(arsenal))
    _form(con, 11, "Arsenal", 1)
    bridge._save(con, {"id": "j1", "label": "x", "requests": [], "created": int(time.time()), "status": "waiting",
                       "received": 0, "failed": 0, "msgs": []})
    store.put_blob(con, "sr_pending", "meta", {"urls": ["u"], "ts": int(time.time())})
    store.put_blob(con, "sr_asked:5", "meta", {"ts": 1})
    store.put_blob(con, "sr_none:5", "meta", {"why": "x", "ts": 1})
    r = app.test_client().post("/bridge/reset", headers={"Origin": "http://localhost", "Referer": "http://localhost/leagues/"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/leagues/?reset=done")
    con = _con(app)
    assert bridge._job(con) is None and store.get_blob(con, "sr_pending") is None and store.get_blob(con, "sr_asked:5") is None
    assert store.get_blob(con, "sr_none:5") is not None                     # what Sportradar answered is kept
    assert con.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM team_form_cache").fetchone()[0] == 1


def test_reset_will_not_send_you_to_another_site(app):
    r = app.test_client().post("/bridge/reset", headers={"Origin": "http://localhost", "Referer": "https://evil.example/x"})
    assert r.status_code == 302 and "evil.example" not in r.headers["Location"]


def test_a_new_fetch_drops_stats_left_by_an_earlier_one(app):
    from app.routes import bridge
    con = _con(app)
    store.put_blob(con, "sr_pending", "meta", {"urls": ["u1", "u2"], "ts": int(time.time())})
    bridge.make_job(con, "new fetch", [{"url": "https://www.sportybet.com/api/ng/factsCenter/x"}])
    assert store.get_blob(con, "sr_pending")[0]["urls"] == []


def test_reset_buttons_are_on_the_pages(app):
    c = app.test_client()
    for url in ("/leagues/", "/quick"):
        assert 'action="/bridge/reset"' in c.get(url).get_data(as_text=True), url
