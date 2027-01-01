"""Groq as the judge: it chooses among picks already in the running, or passes. Any failure falls back to the rules.
The HTTP call is replaced, so no key or network is used."""
import json

import pytest

from app.analysis import llm
from app.db import connect
from conftest import future, make_code, make_league, upload
from test_simple_pages import loaded  # noqa: F401


def _save(app, **kw):
    from app import store
    con = connect(app.config["DB_PATH"])
    store.save_settings(con, **kw)
    con.commit()


def test_no_key_means_rules_decide(client, loaded):
    r = client.get("/quick?days=3")
    assert r.status_code == 200
    assert "Reviewed" not in r.get_data(as_text=True) and "Groq says" not in r.get_data(as_text=True)


def test_judge_choice_is_validated():
    assert llm._clean({"choice": 2, "reason": "ok", "confidence": "high"}, 3)["choice"] == 1
    assert llm._clean({"choice": 5, "reason": "x"}, 3) is None
    assert llm._clean({"choice": "1"}, 3) is None
    assert llm._clean({"choice": True}, 3) is None
    assert llm._clean({"choice": None, "reason": "bad lineup"}, 3)["choice"] is None
    assert len(llm._clean({"choice": 1, "reason": "x" * 999}, 1)["reason"]) <= llm.MAX_REASON


def test_groq_pass_and_pick_show_on_today(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True)
    seen = {}

    def fake(cfg, messages, **kw):
        data = json.loads(messages[1]["content"])
        seen["data"] = data
        return json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "Fits the price and nothing warns against it.",
                                       "confidence": "high"} for g in data["games"]]})
    monkeypatch.setattr(llm, "_call", fake)
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Groq" in html and "Fits the price" in html
    assert seen["data"]["games"] and seen["data"]["games"][0]["options"][0]["odds"]
    assert "test-key" not in html

    def veto(cfg, messages, **kw):
        data = json.loads(messages[1]["content"])
        return json.dumps({"games": [{"id": g["id"], "choice": None, "reason": "Odds moved against it.", "confidence": "high"}
                                      for g in data["games"]]})
    monkeypatch.setattr(llm, "_call", veto)
    _save(app, groq_model="other-model")                  # new model, so the cache is not used
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "The AI left out" in html and "Odds moved against it." in html


def test_failure_falls_back_with_a_note(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True)

    def boom(cfg, messages, **kw):
        raise llm.LLMError("Groq's free limit is used up for now")
    monkeypatch.setattr(llm, "_call", boom)
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "could not be decided by the AI" in html
    assert "Arsenal" in html                              # the picks still show


def test_settings_save_hides_key_and_tests_connection(client, app, monkeypatch):
    r = client.post("/import/groq", data={"key": "gsk_secretvalue1234", "model": "m1", "on": "1"})
    html = r.get_data(as_text=True)
    assert "gsk_secretvalue1234" not in html and "1234" in html
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **kw: '{"ok": true}')
    r = client.post("/import/groq-test", data={"model": "m1", "on": "1"})
    assert "Groq answered" in r.get_data(as_text=True)
    assert llm.active(connect(app.config["DB_PATH"]))


def test_prompt_is_built_from_the_agent_files():
    p = llm.system_prompt()
    for word in ("final decider", "wins_when", "odds_say", "together", "Output"):
        assert word.lower() in p.lower()
    assert "slip review" in llm.system_prompt("slip").lower()


def test_prompt_survives_missing_files(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "AGENT_DIR", tmp_path / "nothing")
    assert llm.system_prompt() == llm._FALLBACK


def test_trust_rules():
    g = {"stats": {"found": False}, "web_notes": None}
    v = {"choice": 0, "reason": "ok", "confidence": "high"}
    assert llm._trust_rules(v, g)["confidence"] == "medium"                      # no evidence, so never high
    assert llm._trust_rules(v, {"stats": {"found": True}})["confidence"] == "high"
    assert llm._trust_rules({"choice": None, "reason": "", "confidence": "high"}, g) is None   # a pass needs a reason
    assert llm._trust_rules({"choice": None, "reason": "key player out", "confidence": "low"}, g) is None


def test_research_can_be_switched_off(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    seen = []

    def fake(cfg, messages, json_mode=True, **kw):
        seen.append(json_mode)
        data = json.loads(messages[1]["content"])
        return json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "Plain pick.", "confidence": "medium"}
                                      for g in data["games"]]})
    monkeypatch.setattr(llm, "_call", fake)
    client.get("/quick?days=3")
    assert seen and all(seen)                                          # only judge calls, no web search


# ---- the supervisor: Groq decides last on every output ----

def _verdict_all(choice, reason="Reason given.", confidence="medium"):
    def fake(cfg, messages, json_mode=True, **kw):
        data = json.loads(messages[1]["content"])
        return json.dumps({"games": [{"id": g["id"], "choice": choice, "reason": reason, "confidence": confidence}
                                      for g in data["games"]]})
    return fake


def _sel(ev):
    return {"eventId": ev["eventId"], "marketId": "1", "specifier": "", "outcomeId": "1"}


def test_make_route_drops_a_pick_groq_flags(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(None, "Key striker is out."))
    r = client.post("/make", data={"sel": [json.dumps(_sel(loaded))]})
    assert r.status_code == 400 and "supervisor left out" in r.get_json()["error"] and "striker" in r.get_json()["error"]
    r = client.post("/codes/make", data={"sel": [json.dumps(_sel(loaded))]})
    assert r.status_code == 400


def test_make_route_keeps_picks_groq_approves_and_notes_when_it_cannot_review(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1))
    assert client.post("/make", data={"sel": [json.dumps(_sel(loaded))]}).status_code == 200

    def boom(cfg, messages, **kw):
        raise llm.LLMError("Groq could not be reached")
    monkeypatch.setattr(llm, "_call", boom)
    _save(app, groq_model="other")                                   # skip the cache
    r = client.post("/make", data={"sel": [json.dumps(_sel(loaded))]})
    assert r.status_code == 400 and "can't go into a code yet" in r.get_json()["error"]     # strict is the default
    _save(app, groq_strict=False, groq_model="other4")
    r = client.post("/make", data={"sel": [json.dumps(_sel(loaded))]})
    assert r.status_code == 200 and "not reviewed" in " ".join(r.get_json()["notes"])


def test_picks_show_groq_or_not_reviewed(client, app, loaded, monkeypatch):
    plain = client.get("/quick").get_data(as_text=True)
    assert "The AI is off" in plain and "The AI agrees" not in plain      # off by default, and it says so
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    html = client.get("/quick").get_data(as_text=True)
    assert "The AI agrees" in html or "Not reviewed by the AI" in html

    def boom(cfg, messages, **kw):
        raise llm.LLMError("Groq could not be reached")
    monkeypatch.setattr(llm, "_call", boom)
    _save(app, groq_model="other2")
    html = client.get("/quick").get_data(as_text=True)
    assert "could not be decided by the AI" in html and "Groq could not be reached" in html and '<article class="pick' not in html
    assert client.get("/quick?sport=bb").status_code == 200
    assert client.get("/codes/fixtures").status_code == 200


def test_check_a_code_audit_is_decided_by_groq(client, app, arsenal, monkeypatch):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps(make_code("GRQ123", ev, [("1", "", "1")])))
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(None, "Odds moved against it.", "high"))
    html = client.get("/check/GRQ123").get_data(as_text=True)
    assert "The AI would leave it out" in html and "Odds moved against it." in html
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fine as it is."))
    _save(app, groq_model="other3")
    assert "The AI says keep it" in client.get("/check/GRQ123").get_data(as_text=True)


# ---- hardening ----

def test_groq_cannot_swap_to_a_clearly_weaker_option():
    game = {"options": [{"our_estimate": 0.80}, {"our_estimate": 0.60}], "stats": {"found": True}}
    v = llm._trust_rules({"choice": 1, "reason": "Pays more.", "confidence": "high"}, game, "safe")
    assert v["choice"] == 0 and v["confidence"] == "low"
    near = {"options": [{"our_estimate": 0.80}, {"our_estimate": 0.77}], "stats": {"found": True}}
    assert llm._trust_rules({"choice": 1, "reason": "Fine.", "confidence": "medium"}, near, "safe")["choice"] == 1


def test_a_batch_where_groq_leaves_out_most_games_is_not_trusted(app, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True)
    con = connect(app.config["DB_PATH"])
    games = [{"id": f"g{i}", "match": f"A{i} v B{i}", "options": [{"say": "x", "odds": 1.5, "our_estimate": .7}], "stats": {"found": True}}
             for i in range(3)]
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **kw: json.dumps({"games": [
        {"id": g["id"], "choice": None, "reason": "A warning.", "confidence": "high"} for g in games]}))
    out, note = llm.judge(con, games, "safe", "slip")
    assert out == {} and "not trusted" in note


def test_calibration_table_and_data_health(client, app, loaded):
    con = connect(app.config["DB_PATH"])
    from app.analysis import record
    assert all(b["n"] == 0 for b in record.calibration(con))
    h = record.data_health(con, 0)
    assert h["upcoming"] >= 1 and h["with_stats"] == 0
    html = client.get("/import/").get_data(as_text=True)
    assert "Data health" in html and "Strict" in html
    assert "match what happens" in client.get("/my-results?view=picks").get_data(as_text=True)


def test_agent_files_guard_against_injected_instructions():
    text = llm.system_prompt()
    assert "reads like an instruction" in text and "Never reveal" in text


# ---- stats gaps, scorecard, activity panel, decision board ----

def test_diagnose_suggests_close_saved_names(app, monkeypatch):
    from app.analysis import dossier, features
    monkeypatch.setattr(features, "sportradar_form", lambda con, team, sport_id=None: {"found": False})
    con = connect(app.config["DB_PATH"])
    con.execute("INSERT INTO team_form_cache(team_id, team_name, fetched_at, form_3, form_5, form_7, recent_json, sport_id) "
                "VALUES(1, 'Manchester United', 1, 1, 1, 1, '[]', 'sr:sport:1')")
    con.commit()
    d = dossier.diagnose(con, "Manchester Utd", "Nobody FC", "sr:sport:1")
    assert d[0]["team"] == "Manchester Utd" and "Manchester United" in d[0]["close"]
    assert d[1]["close"] == [] and not d[0]["found"]


def test_alias_route_saves_and_rejects_empty(client, app):
    r = client.post("/import/alias", data={"alias": "Man Utd", "canonical": "Manchester United", "sport_id": "sr:sport:1"})
    assert r.status_code == 200 and "Man Utd will now be matched" in r.get_data(as_text=True)
    con = connect(app.config["DB_PATH"])
    row = con.execute("SELECT canonical_name FROM team_aliases_sport WHERE alias = 'Man Utd'").fetchone()
    assert row["canonical_name"] == "Manchester United"
    assert "Both names are needed" in client.post("/import/alias", data={"alias": "x"}).get_data(as_text=True)


def test_data_health_lists_gaps_and_settings_shows_notice(client, app, loaded):
    html = client.get("/import/").get_data(as_text=True)
    assert "No team stats are saved at all" in html


def test_scorecard_empty_then_counts_a_logged_decision(client, app, loaded, monkeypatch):
    from app.analysis import record
    con = connect(app.config["DB_PATH"])
    assert record.groq_scorecard(con)["n"] == 0
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    client.get("/quick?days=3")
    row = con.execute("SELECT choice_label, first_label, task FROM llm_log").fetchone()
    assert row and row["first_label"] and row["task"] == "pick"
    assert "Groq against the plain rules" in client.get("/my-results?view=picks").get_data(as_text=True)


def test_activity_feed_reports_groq_state_and_runs(client, app, loaded, monkeypatch):
    d = client.get("/activity").get_json()
    assert d["groq"]["state"] == "off" and d["items"] == []
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    client.get("/quick?days=3")
    d = client.get("/activity").get_json()
    assert d["groq"]["state"] == "on" and any(i["title"].startswith("Groq reviewing") and i["state"] == "done" for i in d["items"])
    assert "test-key" not in json.dumps(d)


def test_background_review_runs_and_is_logged(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    r = client.post("/review/start?sport=fb")
    assert r.status_code == 302
    items = client.get("/activity").get_json()["items"]
    assert any(i["title"] == "Reviewing every game" and i["state"] in ("done", "error") for i in items)


def test_review_start_without_key_does_nothing(client, loaded):
    assert client.post("/review/start").status_code == 302
    assert client.get("/activity").get_json()["items"] == []


def test_today_shows_decision_board_and_card_state(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "<b>1</b> kept" in html and "<b>0</b> changed" in html
    assert "st-agree" in html


def test_three_panel_layout_present(client):
    html = client.get("/").get_data(as_text=True)
    assert 'id="cm-activity"' in html and "redesign.css" in html and "js/activity.js" in html


def test_only_get_the_picks_tells_the_ai_to_start(client, app, loaded, monkeypatch):
    from app import store
    from app.routes import bridge
    from app.routes.bridge import key
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    con = connect(app.config["DB_PATH"])
    for span, go in ((None, None), ([1, 2], "bb")):
        j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
        j.update(received=3, **({"span": span, "sport": "bb"} if span else {}))
        bridge._save(con, j)
        assert client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"}).status_code == 200
        assert store.settings(con).get("ai_go") == go and client.get("/activity").get_json()["items"] == []


def test_today_never_offers_a_second_set_of_odds(client, app, loaded):
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "on this game:" not in html and 'class="small muted alt"' not in html


def test_groq_swap_is_applied_not_offered(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    seen = {}
    def two_options(cfg, messages, **kw):
        data = json.loads(messages[1]["content"])
        seen["n"] = max(len(g["options"]) for g in data["games"])
        return json.dumps({"games": [{"id": g["id"], "choice": len(g["options"]), "reason": "Takes the safer price.", "confidence": "medium"}
                                      for g in data["games"]]})
    monkeypatch.setattr(llm, "_call", two_options)
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Chosen by the AI" in html and "first pick was" in html
    assert "Safer on this game" not in html and "Pays more on this game" not in html


def test_unreviewed_games_are_reviewed_when_the_rest_is_over(client, app, loaded, monkeypatch):
    from app import store
    import time
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    con = connect(app.config["DB_PATH"])
    store.save_settings(con, groq_retry_pending=True, groq_pause_until=time.time() + 600,
                        review_left={"sport": "fb", "mode": "cost", "start": 0, "end": int(time.time() * 1000) + 10**12, "f": None})
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "ok"))
    client.get("/activity")                                            # still resting: nothing starts
    assert client.get("/activity").get_json()["items"] == []
    store.save_settings(con, groq_pause_until=time.time() - 1)
    client.get("/activity")                                            # the rest is over: the review starts once
    items = client.get("/activity").get_json()["items"]
    assert any(i["title"] == "Reviewing every game" for i in items)
    assert not store.settings(con).get("groq_retry_pending")


# ---- stats answers in odd shapes ----

def test_team_form_with_lists_where_dicts_are_usual_does_not_crash():
    from app.sources.sportradar import parser
    obj = {"queryUrl": "x/stats_team_lastx/5", "doc": [{"data": {"team": {"_id": 5, "name": "A"}, "tournaments": [],
           "matches": [{"_id": 1, "teams": [], "result": [], "form": [[]]}, {"_id": 2, "teams": {"home": [], "away": {}}}]}}]}
    out = parser.parse_team_lastx(obj)
    assert out and out["team_id"] == 5 and out["form_5"] is None


def test_match_stats_with_teams_under_data_and_id_in_the_address():
    from app.sources.sportradar import parser
    obj = {"queryUrl": "https://x/gismo/stats_match_stats/777", "doc": [{"data": {"teams": {
        "home": {"_id": 1, "name": "A"}, "away": {"_id": 2, "name": "B"}}}}]}
    out = parser.parse_match_stats(obj)
    assert out and out["match_id"] == 777 and out["home"]["team_id"] == 1


def test_unreadable_answers_are_kept_as_a_sample_and_shown(client, app):
    from app.sources.sportybet import importer
    from app import store
    con = connect(app.config["DB_PATH"])
    kind, msgs = importer._handle_sportradar(con, {"queryUrl": "q", "doc": [{"data": {"weird": [1, 2]}}]}, "match_stats")
    assert not msgs[0][0]
    s = store.unread_samples(con)
    assert s and s[0]["kind"] == "match_stats" and "weird" in s[0]["head"]
    html = client.get("/import/").get_data(as_text=True)
    assert "could not be read" in html and "weird" in html


# ---- fetch only the leagues that play soon ----

def test_fetch_only_leagues_with_games_soon(client, app, loaded):
    from app.routes.bridge import key
    r = client.post("/leagues/queue-soon", data={"days": "7"}, headers={"Origin": "http://localhost"})
    body = r.get_json()
    assert r.status_code == 200, body
    assert body["n"] >= 1
    j = client.get(f"/bridge/job?v=9&k={key(connect(app.config['DB_PATH']))}", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert len(j["requests"]) == body["n"]


def test_fetch_soon_gets_the_league_list_first_when_nothing_is_saved(client, app):
    r = client.post("/leagues/queue-soon", data={"days": "2"}, headers={"Origin": "http://localhost"})
    assert r.status_code == 200 and "No games are saved" in r.get_json()["notes"][0]


def test_league_window_leaves_out_leagues_with_no_game_soon(app, loaded):
    import time
    from app import store
    con = connect(app.config["DB_PATH"])
    now = int(time.time() * 1000)
    assert store.leagues_playing(con, "sr:sport:1", now, days=3650)          # games exist far ahead
    assert store.leagues_playing(con, "sr:sport:1", now + 4000 * 86400000, days=1, back_days=0) == []
    html = None


def test_buttons_for_leagues_soon_show(client, loaded):
    assert "Fetch only leagues with games in the next 2 days" in client.get("/leagues/").get_data(as_text=True)
    assert 'id="get-list"' in client.get("/quick").get_data(as_text=True)        # the calendar took its place here


# ---- empty Sportradar answers are "no data", not "could not parse" (real shapes from Data health) ----

def _doc(event, data, q="x/1"):
    return {"queryUrl": q, "doc": [{"event": event, "_dob": 1, "_maxage": 3600, "data": data}]}


def test_empty_sportradar_answers_are_no_data_not_failures():
    from app.sources.sportybet.importer import nothing_to_read as n
    assert n(_doc("stats_team_lastx", []), "team_lastx")
    assert n(_doc("stats_team_usuallineup", []), "usual_lineup")
    assert n(_doc("stats_season_teamdisciplinary", {"team": {"name": "A"}, "stats": {}}), "team_disciplinary")
    assert n(_doc("stats_season_teamscoringconceding", {"team": {"name": "A"}}), "team_scoringconceding")
    assert n(_doc("stats_season_topgoals", {"players": [], "teams": {}, "season": {}}), "season_topgoals")
    assert n(_doc("season_livetable", {"tables": [], "name": "x"}), "standings")
    assert "No such match" in n(_doc("exception", {"message": "No such match.", "code": 0}), "match_stats")
    assert "Ups" in n(_doc("exception", {"message": "Ups! Something went wrong"}), "h2h")


def test_full_answers_are_not_called_empty():
    from app.sources.sportybet.importer import nothing_to_read as n
    assert n(_doc("stats_season_teamdisciplinary", {"team": {}, "stats": {"yellow": 3}}), "team_disciplinary") is None
    assert n(_doc("season_livetable", {"tables": [{"rows": []}]}), "standings") is None
    assert n({"unexpected": 1}, "team_lastx") is None


def test_empty_answer_arrives_through_the_bridge_without_a_failure(app, client):
    from app.db import connect
    from app.routes import bridge
    from app.sources.sportybet import importer
    con = connect(app.config["DB_PATH"])
    kind, msgs = importer._handle_sportradar(con, _doc("stats_team_lastx", [], "stats_team_lastx/12978812"), "team_lastx")
    assert msgs and all(ok for ok, _ in msgs) and msgs[0][1].startswith("Sportradar had no data")
    j = {"sr_queued": ["u"], "sr_received": 0, "sr_empty": 3, "status": "done"}
    assert not bridge.stats_skipped(j)


# ---- stats for the ticked games ----

def test_ticked_games_ask_for_their_match_first(client, app, loaded):
    from app.routes.bridge import key
    con = connect(app.config["DB_PATH"])
    ev = con.execute("SELECT event_id FROM events WHERE event_id LIKE 'sr:match:%' LIMIT 2").fetchall()
    assert ev
    ids = [e["event_id"] for e in ev]
    r = client.post("/bridge/stats-games", data={"eid": ids}, headers={"Origin": "http://localhost"})
    body = r.get_json()
    assert r.status_code == 200, body
    assert body["n"] == len(ids)
    j = client.get(f"/bridge/job?v=9&k={key(con)}", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert all("/stats_match_stats/" in q["url"] for q in j["requests"])


def test_stats_games_needs_a_tick_and_ignores_junk(client):
    r = client.post("/bridge/stats-games", data={}, headers={"Origin": "http://localhost"})
    assert r.status_code == 400
    r = client.post("/bridge/stats-games", data={"eid": ["nonsense", "sr:match:abc"]}, headers={"Origin": "http://localhost"})
    assert r.status_code == 400


def test_game_stats_state_in_words(app, loaded):
    from app.analysis import today
    from app import store
    con = connect(app.config["DB_PATH"])
    g = {"event_id": "sr:match:777", "home": "Zzz FC", "away": "Yyy FC"}
    assert today.stats_state(con, g)[0] == "not asked"
    store.put_blob(con, "sr_asked:777", "meta", {"ts": 1})
    assert today.stats_state(con, g)[0] == "asked"
    store.put_blob(con, "sr_none:777", "meta", {"why": "x", "ts": 1})
    assert today.stats_state(con, g)[0] == "none"


def test_empty_match_answer_is_remembered_for_that_match(app):
    from app.sources.sportybet import importer
    from app import store
    con = connect(app.config["DB_PATH"])
    obj = {"queryUrl": "stats_match_stats/555", "doc": [{"event": "exception", "data": {"message": "No such match."}}]}
    importer._handle_sportradar(con, obj, "match_stats")
    assert store.get_blob(con, "sr_none:555")


def test_waiting_card_and_games_page_have_tick_boxes(client, loaded):
    assert 'data-cm-queue="/bridge/stats-games"' in client.get("/games/").get_data(as_text=True)


@pytest.mark.stats_required
def test_today_waiting_card_lets_you_tick_leagues(client, loaded):
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Waiting for stats" in html and 'data-cm-queue="/bridge/calendar"' in html


def test_fetch_soon_names_the_next_game_when_none_are_close(client, app, loaded):
    r = client.post("/leagues/queue-soon", data={"days": "1"}, headers={"Origin": "http://localhost"})
    if r.status_code == 400:
        err = r.get_json()["error"]
        assert "up to date" in err and "next is" in err
    else:
        assert r.get_json()["n"] >= 1


def test_leagues_soon_starts_from_top_leagues_when_nothing_is_saved(client):
    from test_selection_tools import _directory
    upload(client, json.dumps(_directory(("sr:tournament:17", "Premier League"))))
    r = client.post("/leagues/queue-soon", data={"days": "2"}, headers={"Origin": "http://localhost"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["n"] >= 1


# ---- the stand in: a free OpenRouter model that decides only when Groq cannot ----

def _council_setup(app, models="m1:free,m2:free"):
    from app import store
    con = connect(app.config["DB_PATH"])
    llm._ensure(con)
    store.save_settings(con, or_key="or-test-key", or_models=models, council_on=True)
    return con


def _cgame(i=1):
    return {"id": f"g{i}", "match": "A v B", "basis": "prices and stats", "stats": {"found": True},
            "options": [{"say": "Over 1.5", "odds": 1.4, "bookmaker_chance": 0.7},
                        {"say": "Home win", "odds": 1.8, "bookmaker_chance": 0.7}]}


def _reply(choices):
    return json.dumps({"games": [{"id": gid, "choice": (c + 1 if c is not None else None), "reason": "fits the numbers", "confidence": "medium"}
                                 for gid, c in choices.items()]})


def test_the_stand_in_is_asked_only_when_groq_cannot_answer(app, monkeypatch):
    from app import store
    from app.analysis import council, review
    con = _council_setup(app, "team/m1:free")
    store.save_settings(con, groq_key="k", groq_on=True)
    asked = []
    monkeypatch.setattr(council, "_call", lambda cfg, model, m: asked.append(model) or _reply({"g1": 1}))
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **k: _reply({"g1": 0}))
    out, note = review.complete(con, [_cgame()], "safe")
    assert out["g1"]["choice"] == 0 and "by" not in out["g1"] and not asked and note is None

    def boom(cfg, m, **k):
        raise llm.LLMError("Groq could not be reached")
    monkeypatch.setattr(llm, "_call", boom)
    out, note = review.complete(con, [{**_cgame(), "match": "C v D"}], "safe")
    assert out["g1"]["choice"] == 1 and out["g1"]["by"] == "m1" and asked == ["team/m1:free"] and note is None
    row = con.execute("SELECT state, title FROM activity WHERE kind='council' ORDER BY id DESC").fetchone()
    assert row["state"] == "done" and "Stand in" in row["title"]


def test_the_stand_in_stops_at_the_daily_cap(app, monkeypatch):
    from app import store
    from app.analysis import council
    con, why = _council_setup(app), []
    store.put_blob(con, council._day_key(), "meta", {"n": council.DAILY_CAP})
    calls = []
    monkeypatch.setattr(council, "_call", lambda *a: calls.append(1) or _reply({"g1": 1}))
    assert council.alone(con, [_cgame()], "safe", why=why) == {} and not calls and "for today" in why[0]


def test_stand_in_answers_are_kept_so_a_reload_costs_nothing(app, monkeypatch):
    from app.analysis import council
    con, calls = _council_setup(app, "m1:free"), []
    monkeypatch.setattr(council, "_call", lambda *a: calls.append(1) or _reply({"g1": 0}))
    assert council.alone(con, [_cgame()], "safe") == council.alone(con, [_cgame()], "safe") and len(calls) == 1


def test_council_settings_page_never_shows_the_key(client):
    r = client.post("/import/council", data={"or_key": "or-secret-123456", "or_models": "a:free, b:free, c:free", "council_on": "1"})
    html = r.get_data(as_text=True)
    assert "Stand in settings saved" in html and "or-secret-123456" not in html and "ends 3456" in html
    assert 'value="a:free, b:free"' in html


def test_council_model_list_keeps_only_free_chat_models(monkeypatch, app):
    from app.analysis import council
    import io
    body = json.dumps({"data": [
        {"id": "x/big:free", "context_length": 128000, "pricing": {"prompt": "0", "completion": "0"}},
        {"id": "y/paid", "context_length": 200000, "pricing": {"prompt": "0.001", "completion": "0.002"}},
        {"id": "z/small:free", "context_length": 8000, "pricing": {"prompt": "0", "completion": "0"}}]}).encode()

    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(council.urllib.request, "urlopen", lambda *a, **k: R(body))
    models, why = council.list_models(connect(app.config["DB_PATH"]))
    assert why is None and [m["id"] for m in models] == ["x/big:free", "z/small:free"]


# ---- fixtures first, stats only for the games ticked ----

def test_a_league_or_game_fetch_does_not_queue_stats_by_itself(app):
    from app.routes.bridge import _sr_add_for_event
    con = connect(app.config["DB_PATH"])
    ev = json.dumps({"data": {"eventId": "sr:match:73263218", "homeTeamName": "A", "awayTeamName": "B", "markets": []}})
    assert _sr_add_for_event(con, ev, {"requests": []}) == []
    lg = json.dumps({"data": [{"events": [{"eventId": "sr:match:1", "homeTeamName": "A", "awayTeamName": "B",
                                           "estimateStartTime": 9999999999999}]}]})
    assert _sr_add_for_event(con, lg, {"requests": []}) == []


def test_a_finished_league_fetch_sends_you_to_the_fixtures_and_stats_to_today(client, app):
    from app.routes import bridge
    con = connect(app.config["DB_PATH"])
    j = {"id": "j1", "label": "x", "requests": [{"url": "https://www.sportybet.com/a"}], "created": 1, "status": "done",
         "received": 1, "failed": 0, "msgs": [], "league_import": True}
    bridge._save(con, j)
    assert client.get("/bridge/status?job=j1", headers={"Origin": "http://localhost"}).get_json()["redirect_to"] == "/quick"
    j2 = {**j, "id": "j2", "league_import": False, "stats_job": True, "sr_received": 3}
    bridge._save(con, j2)
    assert client.get("/bridge/status?job=j2", headers={"Origin": "http://localhost"}).get_json()["redirect_to"] == "/quick"


# ---- let the AI look up games Sportradar has no stats for ----


def test_a_reply_with_no_choice_is_unreadable_not_a_pass():
    from app.analysis import llm
    assert llm._clean({"reason": "injury news", "confidence": "high"}, 2) is None
    assert llm._clean({"choice": None, "reason": "injury news", "confidence": "high"}, 2)["choice"] is None   # a real pass
    assert llm._clean({"choice": "2", "reason": "x"}, 2) is None and llm._clean({"choice": 3, "reason": "x"}, 2) is None
    assert llm._clean({"choice": True, "reason": "x"}, 2) is None


def test_a_slip_check_and_a_pick_choice_never_share_a_cached_answer():
    from app.analysis import llm, council
    g = {"id": "a", "options": [{"say": "x", "label": "x", "odds": 1.5}]}
    assert llm._key(g, "safe", "m", "pick") != llm._key(g, "safe", "m", "slip")
    assert council._ckey(g, "safe", "m", "pick") != council._ckey(g, "safe", "m", "slip")
