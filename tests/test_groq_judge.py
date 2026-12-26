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
    assert "Groq left out" in html and "Odds moved against it." in html


def test_failure_falls_back_with_a_note(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True)

    def boom(cfg, messages, **kw):
        raise llm.LLMError("Groq's free limit is used up for now")
    monkeypatch.setattr(llm, "_call", boom)
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "built-in rules chose" in html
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
    for word in ("final reviewer", "Boundaries", "Decision process", "disguise", "Output"):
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


def test_web_notes_need_a_source_and_a_known_type():
    got = llm._clean_notes({"notes": [{"type": "injury", "text": "Striker out", "source": "club site"},
                                      {"type": "injury", "text": "No source here", "source": ""},
                                      {"type": "gossip", "text": "Odd type", "source": "news"}, "junk"]})
    assert [n["type"] for n in got] == ["injury", "other"]
    assert llm._json_from('Here: {"notes": []} thanks') == {"notes": []}


def test_research_runs_without_stats_feeds_the_judge_and_logs(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=True)
    calls = {"web": 0, "judge": []}

    def fake(cfg, messages, json_mode=True, model=None, **kw):
        if not json_mode:
            calls["web"] += 1
            assert model == llm.RESEARCH_MODEL
            return 'Found: {"notes": [{"type": "lineup", "text": "Rotation expected", "source": "club site"}]}'
        data = json.loads(messages[1]["content"])
        calls["judge"].append(data)
        return json.dumps({"games": [{"id": g["id"], "choice": 1, "reason": "Plain pick.", "confidence": "high"}
                                      for g in data["games"]]})
    monkeypatch.setattr(llm, "_call", fake)
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert calls["web"] >= 1
    sent = calls["judge"][0]["games"][0]
    assert sent["web_notes"][0]["source"] == "club site" and sent["stats"] == {"found": False}
    con = connect(app.config["DB_PATH"])
    row = con.execute("SELECT * FROM llm_log").fetchone()
    assert row["had_web"] == 1 and row["confidence"] == "high"        # web evidence was present, so high may stand
    client.get("/quick?days=3")
    assert calls["web"] == 1                                           # the second load came from the cache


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
    assert r.status_code == 400 and "Groq left out" in r.get_json()["error"] and "striker" in r.get_json()["error"]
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
    assert r.status_code == 400 and "no code was made" in r.get_json()["error"]     # strict is the default
    _save(app, groq_strict=False, groq_model="other4")
    r = client.post("/make", data={"sel": [json.dumps(_sel(loaded))]})
    assert r.status_code == 200 and "not reviewed" in " ".join(r.get_json()["notes"])


def test_singles_pages_show_groq_or_not_reviewed(client, app, loaded, monkeypatch):
    plain = client.get("/leagues/singles").get_data(as_text=True)
    assert "Groq" not in plain                                        # off by default: nothing changes
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    html = client.get("/leagues/singles").get_data(as_text=True)
    assert "Groq agrees" in html or "Not reviewed by Groq" in html

    def boom(cfg, messages, **kw):
        raise llm.LLMError("Groq could not be reached")
    monkeypatch.setattr(llm, "_call", boom)
    _save(app, groq_model="other2")
    assert "Not reviewed by Groq" in client.get("/leagues/singles").get_data(as_text=True)
    assert client.get("/basketball/singles").status_code == 200
    assert client.get("/codes/fixtures").status_code == 200


def test_check_a_code_audit_is_decided_by_groq(client, app, arsenal, monkeypatch):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps(make_code("GRQ123", ev, [("1", "", "1")])))
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(None, "Odds moved against it.", "high"))
    html = client.get("/check/GRQ123").get_data(as_text=True)
    assert "Groq says leave it out" in html and "Odds moved against it." in html
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fine as it is."))
    _save(app, groq_model="other3")
    assert "Groq says keep it" in client.get("/check/GRQ123").get_data(as_text=True)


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
             for i in range(5)]
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **kw: json.dumps({"games": [
        {"id": g["id"], "choice": None, "reason": "A warning.", "confidence": "high"} for g in games]}))
    out, note = llm.judge(con, games, "safe")
    assert out == {} and "not trusted" in note


def test_review_every_game_runs_more_rounds(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=True)
    rounds = []
    real = llm.research
    monkeypatch.setattr(llm, "research", lambda con, games, cached_only=False: (rounds.append(1) or ({}, "Web research covered 8 games this time; reload to cover the rest.")))
    monkeypatch.setattr(llm, "_call", _verdict_all(1))
    client.get("/quick?review=all&days=3")
    assert len(rounds) == 6
    rounds.clear()
    _save(app, groq_model="x9")
    client.get("/quick?days=3")
    assert len(rounds) == 1


def test_calibration_table_and_data_health(client, app, loaded):
    con = connect(app.config["DB_PATH"])
    from app.analysis import record
    assert all(b["n"] == 0 for b in record.calibration(con))
    h = record.data_health(con, 0)
    assert h["upcoming"] >= 1 and h["with_stats"] == 0
    html = client.get("/import/").get_data(as_text=True)
    assert "Data health" in html and "Strict" in html
    assert "match what happens" in client.get("/my-results").get_data(as_text=True)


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
    assert "Groq against the plain rules" in client.get("/my-results").get_data(as_text=True)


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
    assert 'class="board"' in html and "Groq agreed" in html and "Review every game in the background" in html
    assert "st-agree" in html


def test_three_panel_layout_present(client):
    html = client.get("/").get_data(as_text=True)
    assert 'id="cm-activity"' in html and "redesign.css" in html and "js/activity.js" in html


def test_fetch_done_starts_a_review_when_groq_is_on(client, app, loaded, monkeypatch):
    from app import store
    from app.routes import bridge
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    con = connect(app.config["DB_PATH"])
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    j["received"] = 3
    bridge._save(con, j)
    from app.routes.bridge import key
    r = client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"})
    assert r.status_code == 200
    items = client.get("/activity").get_json()["items"]
    assert any(i["title"] == "Reviewing every game" for i in items)


def test_fetch_done_does_nothing_without_groq(client, app, loaded):
    from app.routes import bridge
    con = connect(app.config["DB_PATH"])
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    j["received"] = 3
    bridge._save(con, j)
    from app.routes.bridge import key
    assert client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"}).status_code == 200
    assert client.get("/activity").get_json()["items"] == []


# ---- edge numbers and the overlap finder ----

def test_edge_numbers():
    from app.analysis import edge
    c = {"odds": 2.0, "prob": 0.48, "adjusted": 0.55, "push": 0.0, "basis": "prices and stats"}
    e = edge.numbers(c, bankroll=1000, fraction=0.25)
    assert abs(e["ev"] - 0.10) < 1e-9 and abs(e["margin"] - 0.04) < 1e-9
    assert 0 < e["share"] <= 0.05 and e["cash"] == round(1000 * e["share"], 2)
    flat = edge.numbers({**c, "basis": "prices only", "adjusted": 0.48}, bankroll=1000)
    assert flat["share"] == 0 and flat["cash"] is None and "prices alone" in flat["note"]
    losing = edge.numbers({**c, "adjusted": 0.40})
    assert losing["share"] == 0 and "No edge" in losing["note"]
    assert edge.numbers({"odds": 1.0, "prob": 0.5, "adjusted": 0.5}) is None


def test_cards_show_edge_margin_stake(client, loaded):
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "<span>Edge</span>" in html and "<span>Margin</span>" in html and "<span>Stake</span>" in html


def test_overlap_finder_kinds(client, arsenal):
    from app.analysis import codes, overlap
    def leg(mid, spec, pick, key):
        return {"event_id": "e1", "match": "Arsenal v Leeds United", "market_id": mid, "specifier": spec, "pick": pick,
                "market": "", "sel_key": key, "sport_id": "sr:sport:1"}
    nested = overlap.find([leg("18", "total=1.5", "Over 1.5", "a"), leg("18", "total=2.5", "Over 2.5", "b")])
    assert len(nested) == 1 and nested[0]["kind"] == "nested" and "alone" in nested[0]["why"]
    opposite = overlap.find([leg("18", "total=2.5", "Over 2.5", "a"), leg("18", "total=2.5", "Under 2.5", "b")])
    assert opposite[0]["kind"] == "opposite" and "cannot win" in opposite[0]["why"]
    twice = overlap.find([leg("1", "", "Home", "a"), leg("1", "", "Home", "a")])
    assert twice[0]["kind"] == "same"
    other_games = overlap.find([leg("1", "", "Home", "a"), {**leg("1", "", "Away", "b"), "event_id": "e2"}])
    assert other_games == []


def test_check_code_page_lists_overlaps(client, arsenal):
    from conftest import make_code
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps(make_code("OVLP01", ev, [("18", "total=1.5", "12"), ("18", "total=2.5", "12")])))
    r = client.get("/check/OVLP01")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Picks that overlap" in html and "tighter pick" in html
    upload(client, json.dumps(make_code("CLEAN01", ev, [("1", "", "1")])))
    assert "Picks that overlap" not in client.get("/check/CLEAN01").get_data(as_text=True)


def test_env_file_is_read_but_never_overrides(tmp_path, monkeypatch):
    import os
    from app import config
    p = tmp_path / ".env"
    p.write_text('# note\nGROQ_API_KEY="from-file"\nCM_BLANK=\nCM_OTHER = two\n')
    for k in ("GROQ_API_KEY", "CM_BLANK", "CM_OTHER"):
        monkeypatch.setenv(k, "placeholder")         # so the test's changes are undone to 'not set'
        monkeypatch.delenv(k)
    config.load_env_file(str(p))
    assert os.environ["GROQ_API_KEY"] == "from-file" and os.environ["CM_OTHER"] == "two" and "CM_BLANK" not in os.environ
    monkeypatch.setenv("GROQ_API_KEY", "already")
    config.load_env_file(str(p))
    assert os.environ["GROQ_API_KEY"] == "already"
    for k in ("GROQ_API_KEY", "CM_OTHER"):
        monkeypatch.delenv(k)


def test_shipped_env_template_is_blank():
    import pathlib
    for name in (".env", ".env.example"):
        t = pathlib.Path(__file__).resolve().parents[1] / name
        if t.exists():
            assert "GROQ_API_KEY=\n" in t.read_text() or t.read_text().rstrip().endswith("GROQ_API_KEY=")


# ---- merged menu ----

def test_merged_pages_have_sport_switch_and_tabs(client):
    assert 'href="/leagues/singles"' in client.get("/basketball/singles").get_data(as_text=True)
    assert 'href="/basketball/singles"' in client.get("/leagues/singles").get_data(as_text=True)
    g = client.get("/games/").get_data(as_text=True)
    assert "Basketball</a>" in g and "/basketball/games" in g
    assert "/games" in client.get("/basketball/games").get_data(as_text=True)
    mine = client.get("/my-results").get_data(as_text=True)
    assert "Bankroll &amp; sizing" in mine
    assert "My results" in client.get("/results/").get_data(as_text=True)


def test_menu_marks_the_right_item_on_merged_pages(client):
    import re
    def active(path):
        html = client.get(path).get_data(as_text=True)
        return re.findall(r'nav-item active"><span class="nav-icon">[^<]*</span> ([^<\n]+)', html)
    assert active("/basketball/singles") == ["Today"]
    assert active("/basketball/games") == ["Games"]
    assert active("/results/") == ["My results"]
    assert active("/codes/combo") == ["Codes"]
    assert active("/codes/batch-surgeon") == ["Codes"] or active("/codes/surgeon") == ["Codes"]


# ---- model list ----

class _Resp:
    def __init__(self, body): self.body = body
    def read(self): return self.body
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_find_working_models_and_use_one(client, app, monkeypatch):
    import urllib.request
    _save(app, groq_key="test-key")
    body = json.dumps({"data": [{"id": "alpha-chat", "active": True, "context_window": 8000},
                                {"id": "whisper-large", "active": True}, {"id": "old-chat", "active": False},
                                {"id": "compound-x", "active": True}]}).encode()
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: _Resp(body))
    html = client.post("/import/groq-models", data={"model": "x"}).get_data(as_text=True)
    assert "alpha-chat" in html and "compound-x" in html and "whisper" not in html and "old-chat" not in html
    assert "test-key" not in html
    monkeypatch.setattr(llm, "_call", lambda cfg, messages, **kw: '{"ok": true}')
    html = client.post("/import/groq-model", data={"model": "alpha-chat"}).get_data(as_text=True)
    assert "Saved alpha-chat for reviewing picks" in html and "Groq answered with alpha-chat" in html
    client.post("/import/groq-model", data={"model": "compound-x", "for": "research"})
    from app import store
    st = store.settings(connect(app.config["DB_PATH"]))
    assert st["groq_model"] == "alpha-chat" and st["groq_research_model"] == "compound-x"


def test_model_list_errors_are_plain(client, app, monkeypatch):
    import urllib.error, urllib.request
    html = client.post("/import/groq-models", data={}).get_data(as_text=True)
    assert "No key saved yet" in html
    _save(app, groq_key="test-key")
    def refuse(req, timeout=0):
        raise urllib.error.HTTPError("u", 401, "no", {}, None)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    assert "the key was refused" in client.post("/import/groq-models", data={}).get_data(as_text=True)


def test_model_not_found_hint(client, app, monkeypatch):
    _save(app, groq_key="test-key")
    def gone(cfg, messages, **kw):
        raise llm.LLMError("that model name was not found")
    monkeypatch.setattr(llm, "_call", gone)
    assert "Find working models" in client.post("/import/groq-test", data={}).get_data(as_text=True)


# ---- a busy database never breaks a page; internals are not shown ----

def test_busy_database_does_not_break_pages(client, app, loaded, monkeypatch):
    import sqlite3
    _save(app, groq_key="test-key", groq_on=True, groq_research=True)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    def locked(con):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(llm, "_ensure", locked)
    for path in ("/leagues/singles", "/basketball/singles", "/quick", "/build?picks=2"):
        r = client.get(path)
        assert r.status_code == 200, path
    assert "Not reviewed" in client.get("/leagues/singles").get_data(as_text=True) or "built-in rules" in client.get("/quick?days=3").get_data(as_text=True)


def test_log_failures_do_not_hide_the_verdicts(client, app, loaded, monkeypatch):
    import sqlite3
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price."))
    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(llm, "_log", locked)
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Fits the price" in html


def test_research_never_holds_a_write_open_while_waiting(client, app, loaded, monkeypatch):
    """Each saved web note is committed at once, so another connection can write while later answers are awaited."""
    _save(app, groq_key="test-key", groq_on=True, groq_research=True)
    seen = {}
    def fake(cfg, messages, **kw):
        if kw.get("model") == cfg["research_model"]:
            seen["calls"] = seen.get("calls", 0) + 1
            return '{"notes": [{"type": "form", "text": "Won last three.", "source": "bbc.com"}]}'
        return _verdict_all(1, "ok")(cfg, messages, **kw)
    monkeypatch.setattr(llm, "_call", fake)
    client.get("/quick?days=3")
    other = connect(app.config["DB_PATH"])
    other.execute("INSERT INTO activity(ts, kind, title, state) VALUES(1, 'x', 'y', 'done')")    # would fail if a write were left open
    other.commit()


def test_internal_workflow_bar_is_gone(client, loaded):
    for path in ("/", "/quick", "/leagues/singles", "/import/", "/results/"):
        html = client.get(path).get_data(as_text=True)
        assert 'class="quant-pipeline"' not in html and "q = 1 / d" not in html and 'sidebar-badge' not in html


# ---- Groq free limit: rest, do not keep knocking ----

def _limit_error(wait):
    import urllib.error
    return urllib.error.HTTPError("u", 429, "slow down", {"retry-after": str(wait)}, None)


def test_free_limit_pauses_groq_and_later_calls_skip(client, app, loaded, monkeypatch):
    import urllib.request
    from app import store
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    calls = []
    def refuse(req, timeout=0):
        calls.append(1)
        raise _limit_error(120)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    con = connect(app.config["DB_PATH"])
    games = [{"id": "g1", "match": "A v B", "tournament": "T", "kickoff": "x", "basis": "b",
              "options": [{"say": "A to win", "odds": 2.0, "chance": 0.5}]}]
    out, note = llm.judge(con, games, "safe")
    assert out == {} and "free limit is used up until" in note
    assert llm.paused_until(con) > 0
    n = len(calls)
    out, note = llm.judge(con, games, "safe")          # no second request while resting
    assert len(calls) == n and "used up until" in note
    st = client.get("/activity").get_json()["groq"]
    assert st["paused_until"]
    assert store.settings(con).get("groq_pause_until")


def test_background_review_skips_while_resting(client, app, loaded, monkeypatch):
    from app import store
    import time
    _save(app, groq_key="test-key", groq_on=True, groq_research=False, groq_pause_until=time.time() + 600)
    monkeypatch.setattr(llm, "_call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    client.post("/review/start")
    assert client.get("/activity").get_json()["items"] == []


def test_wait_time_formats():
    assert llm._seconds("7m12.5s") == 432.5 and llm._seconds("1.2s") == 1.2
    assert llm._seconds("350ms") == 0.35 and llm._seconds("30") == 30.0 and llm._seconds("") is None


def test_batches_are_small():
    assert llm.BATCH <= 5


# ---- stats that were lined up but never arrived are named ----

def test_skipped_stats_are_named_in_summary_and_panel(client, app, loaded):
    from app.routes import bridge
    from app.routes.bridge import key
    con = connect(app.config["DB_PATH"])
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    j["received"] = 2
    j["sr_queued"] = ["https://lmt.fn.sportradar.com/a", "https://lmt.fn.sportradar.com/b"]
    bridge._save(con, j)
    r = client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"})
    assert "Team stats were NOT fetched" in r.get_json()["summary"]
    job = client.get("/activity").get_json()["job"]
    assert job["stats_note"] and "Statistics tab" in job["stats_note"]
    assert client.get("/bridge/job?v=6&k=" + key(con), headers={"Origin": "https://www.sportybet.com"}).get_json()["requests"] == []   # no pass yet, nothing to run


def test_arrived_stats_give_no_warning(client, app, loaded):
    from app.routes import bridge
    from app.routes.bridge import key
    con = connect(app.config["DB_PATH"])
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    j["received"] = 2
    j["sr_queued"] = ["https://lmt.fn.sportradar.com/a"]
    j["sr_received"] = 1
    bridge._save(con, j)
    r = client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"})
    assert "NOT fetched" not in r.get_json()["summary"]


def test_skipped_stats_are_fetched_when_a_pass_shows_up(client, app, loaded):
    from app.routes import bridge
    from app.routes.bridge import key, GISMO_BASE
    con = connect(app.config["DB_PATH"])
    urls = [f"{GISMO_BASE}/stats_team_lastx/{n}" for n in (11, 22)]
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    j["received"] = 2
    j["sr_queued"] = urls
    bridge._save(con, j)
    client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"})
    far = 4102444800                                   # a pass that is valid
    r = client.get(f"/bridge/job?v=6&k={key(con)}&srt=exp={far}~hmac=abc", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert [q["url"] for q in r["requests"]] == urls and all(q["sr_gismo"] for q in r["requests"])
    r = client.get(f"/bridge/job?v=6&k={key(con)}&srt=exp={far}~hmac=abc", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert r["requests"] == []                          # used once


def test_panel_reports_the_stats_pass(client, app, loaded):
    from app.routes import bridge
    from app.routes.bridge import key
    con = connect(app.config["DB_PATH"])
    assert client.get("/activity").get_json()["stats_pass"] is None
    far = 4102444800
    client.get(f"/bridge/job?v=6&k={key(con)}&srt=exp={far}~hmac=abc", headers={"Origin": "https://www.sportybet.com"})
    assert client.get("/activity").get_json()["stats_pass"] == far
    assert 'id="act-pass"' in client.get("/").get_data(as_text=True)


def test_league_games_queue_their_stats_when_a_pass_is_saved(client, app, loaded):
    """With a pass saved, the button is handed the pass with its job, so queued stats are fetched in the same trip."""
    from app.routes import bridge
    from app.routes.bridge import key
    con = connect(app.config["DB_PATH"])
    far = 4102444800
    bridge._save_sr_token(con, f"exp={far}~hmac=abc")
    bridge.make_job(con, "League games", [{"url": "https://www.sportybet.com/x"}])
    r = client.get(f"/bridge/job?v=6&k={key(con)}", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert r["sr_token"] == f"exp={far}~hmac=abc" and r["requests"]


def test_unused_response_types_are_not_counted_as_unreadable(client, app, loaded):
    from app.routes import bridge
    from app.routes.bridge import key
    con = connect(app.config["DB_PATH"])
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    k = key(con)
    r = client.post(f"/bridge/import?job={j['id']}&k={k}", data='{"bizCode": 10000, "data": {"foo": 1}}',
                    headers={"Origin": "https://www.sportybet.com"})
    got = client.get(f"/bridge/status?job={j['id']}&k={k}", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert not any("isn't a response type" in str(m) for m in got.get("msgs", []))


# ---- games wait for their stats ----

@pytest.mark.stats_required
def test_games_without_stats_wait_and_are_not_reviewed(client, app, loaded, monkeypatch):
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    asked = []
    monkeypatch.setattr(llm, "_call", lambda cfg, messages, **kw: asked.append(1) or "{}")
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Waiting for stats" in html and "Statistics tab" in html
    assert not asked                                    # Groq was not asked about games that have no stats yet
    assert 'class="pick' not in html


def test_switch_off_lets_prices_only_games_through(client, app, loaded):
    html = client.get("/quick?days=3").get_data(as_text=True)    # the test suite default allows them
    assert "Waiting for stats" not in html


def test_settings_switch_saves(client, app):
    from app import store
    client.post("/import/need-stats", data={"need": "1"})
    assert store.settings(connect(app.config["DB_PATH"])).get("need_stats") is True
    html = client.post("/import/need-stats", data={}).get_data(as_text=True)
    assert store.settings(connect(app.config["DB_PATH"])).get("need_stats") is False
    assert "judged on prices alone" in html


@pytest.mark.stats_required
def test_games_with_stats_are_reviewed_as_before(client, app, loaded, monkeypatch):
    from app.analysis import reasoning
    real = reasoning.reason_match
    def with_stats(*a, **k):
        mr = real(*a, **k)
        for r in mr["by_label"].values():
            r["basis"] = "prices and stats"
        return mr
    monkeypatch.setattr(reasoning, "reason_match", with_stats)
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "Fits the price and the stats."))
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Waiting for stats" not in html and "Fits the price and the stats" in html


# ---- one button to get the stats of every upcoming game ----

def test_stats_button_on_the_pages_that_need_stats(client, loaded):
    for url in ("/quick", "/leagues/singles", "/basketball/singles"):
        assert "Get stats for these games" in client.get(url).get_data(as_text=True), url


def test_stats_queue_builds_one_job_for_all_games(client, app, loaded):
    from app.routes.bridge import GISMO_BASE, key
    con = connect(app.config["DB_PATH"])
    r = client.post("/bridge/stats-queue", data={"sport": "fb", "days": "all"}, headers={"Origin": "http://localhost"})
    body = r.get_json()
    assert r.status_code == 200, body
    assert body["n"] >= 1 and body["notes"] and "Statistics tab" in body["notes"][0]     # no pass yet, so it says so
    far = 4102444800
    j = client.get(f"/bridge/job?v=6&k={key(con)}&srt=exp={far}~hmac=abc", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert j["requests"] and all(q["sr_gismo"] and q["url"].startswith(GISMO_BASE) for q in j["requests"])
    st = client.get(f"/bridge/status?job={j['id']}").get_json()
    assert st["sr_total"] == 0 and st["total"] == len(j["requests"])            # shown as one stats job, not 0 of N items


# ---- stats before decisions, on every page that shows picks ----

@pytest.mark.stats_required
def test_value_singles_hold_games_until_their_stats_are_in(client, app, loaded):
    for url in ("/leagues/singles",):
        html = client.get(url).get_data(as_text=True)
        assert "Waiting for stats" in html
        assert "sig-chip" not in html                      # no pick rows were shown for games without stats


def test_review_waits_for_stats(client, app, loaded, monkeypatch):
    from app.routes import bridge
    from app.routes.bridge import key
    from app import store
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    store.save_settings(connect(app.config["DB_PATH"]), need_stats=True)
    monkeypatch.setattr(llm, "_call", _verdict_all(1, "ok"))
    con = connect(app.config["DB_PATH"])
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    j["received"] = 3
    bridge._save(con, j)
    client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"})
    assert client.get("/activity").get_json()["items"] == []          # games came without stats: no review yet
    j = bridge.make_job(con, "Fetch leagues", [{"url": "https://www.sportybet.com/x"}])
    j["received"] = 3
    j["sr_received"] = 5
    bridge._save(con, j)
    client.post(f"/bridge/done?job={j['id']}&k={key(con)}", headers={"Origin": "https://www.sportybet.com"})
    assert any(i["title"] == "Reviewing every game" for i in client.get("/activity").get_json()["items"])


# ---- no second odds offered; unreviewed games are retried ----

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
    assert "Groq took this one" in html or "Groq agrees" in html
    assert "Safer on this game" not in html and "Pays more on this game" not in html


def test_unreviewed_games_are_reviewed_when_the_rest_is_over(client, app, loaded, monkeypatch):
    from app import store
    import time
    _save(app, groq_key="test-key", groq_on=True, groq_research=False)
    con = connect(app.config["DB_PATH"])
    store.save_settings(con, groq_retry_pending=True, groq_pause_until=time.time() + 600)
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
    j = client.get(f"/bridge/job?v=6&k={key(connect(app.config['DB_PATH']))}", headers={"Origin": "https://www.sportybet.com"}).get_json()
    assert len(j["requests"]) == body["n"]


def test_fetch_soon_says_what_is_missing_when_nothing_is_saved(client, app):
    r = client.post("/leagues/queue-soon", data={"days": "2"}, headers={"Origin": "http://localhost"})
    assert r.status_code == 400 and "No games are saved" in r.get_json()["error"]


def test_league_window_leaves_out_leagues_with_no_game_soon(app, loaded):
    import time
    from app import store
    con = connect(app.config["DB_PATH"])
    now = int(time.time() * 1000)
    assert store.leagues_playing(con, "sr:sport:1", now, days=3650)          # games exist far ahead
    assert store.leagues_playing(con, "sr:sport:1", now + 4000 * 86400000, days=1, back_days=0) == []
    html = None


def test_buttons_for_leagues_soon_show(client, loaded):
    for url in ("/quick", "/leagues/"):
        assert "Fetch only leagues with games in the next 2 days" in client.get(url).get_data(as_text=True), url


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
    j = client.get(f"/bridge/job?v=6&k={key(con)}", headers={"Origin": "https://www.sportybet.com"}).get_json()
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
def test_today_waiting_card_lets_you_tick_games(client, loaded):
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Waiting for stats" in html
    assert 'name="eid"' in html and "/bridge/stats-games" in html and "stats not asked for yet" in html


def test_fetch_soon_names_the_next_game_when_none_are_close(client, app, loaded):
    r = client.post("/leagues/queue-soon", data={"days": "1"}, headers={"Origin": "http://localhost"})
    if r.status_code == 400:
        err = r.get_json()["error"]
        assert "games are saved" in err and ("next is" in err or "already started" in err)
    else:
        assert r.get_json()["n"] >= 1


def test_leagues_soon_starts_from_top_leagues_when_nothing_is_saved(client):
    from test_selection_tools import _directory
    upload(client, json.dumps(_directory(("sr:tournament:17", "Premier League"))))
    r = client.post("/leagues/queue-soon", data={"days": "2"}, headers={"Origin": "http://localhost"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["n"] >= 1


# ---- the council: Groq plus free OpenRouter reviewers ----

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


def test_council_majority_rules():
    from app.analysis import council
    assert council.decide([0, 0, 1]) == (0, 2, 3, True)
    assert council.decide([0, 1]) == (None, 1, 2, False)
    assert council.decide([0, 1, None]) == (None, 1, 3, False)
    assert council.decide([None, None, 0]) == (None, 2, 3, True)
    assert council.decide([0]) == (0, 1, 1, True)
    assert council.decide([]) == (None, 0, 0, False)


def _groq_cfg(monkeypatch, reply_for=None):
    """Groq is on, and its second look answers with reply_for(game id) (an option index or None)."""
    monkeypatch.setattr(llm, "config", lambda con: {"key": "k", "model": "m", "on": True})
    seen = []

    def call(cfg, msgs, **k):
        seen.append(1)
        return _reply({"g1": reply_for})
    monkeypatch.setattr(llm, "_call", call)
    return seen


def _fake_or(monkeypatch, first, cross=None, referee=None):
    """OpenRouter answers: `first` the supervisor's own review, `cross` its second look, `referee` the second model."""
    from app.analysis import council
    calls = []

    def call(cfg, model, msgs):
        crossing = council.CROSS_NOTE in msgs[0]["content"]
        calls.append((model, crossing))
        if model.startswith("ref") or model == "m2:free":
            return _reply({"g1": referee})
        return _reply({"g1": cross if crossing else first})
    monkeypatch.setattr(council, "_call", call)
    return calls


GROQ0 = {"g1": {"choice": 0, "reason": "ok", "confidence": "medium"}}


def test_two_supervisors_that_agree_need_no_second_look(app, monkeypatch):
    from app.analysis import council
    con = _council_setup(app, "m1:free")
    seen = _groq_cfg(monkeypatch, 0)
    calls = _fake_or(monkeypatch, first=0)
    out, note = council.apply(con, [_cgame()], "safe", GROQ0)
    assert out["g1"]["choice"] == 0 and out["g1"]["reason"].startswith("Groq and m1 agreed")
    assert calls == [("m1:free", False)] and not seen


def test_supervisors_that_differ_read_each_other_and_can_agree(app, monkeypatch):
    from app.analysis import council
    con = _council_setup(app, "m1:free")
    seen = _groq_cfg(monkeypatch, 1)                      # Groq switches to option 2 after reading the other
    calls = _fake_or(monkeypatch, first=1, cross=1)
    out, _ = council.apply(con, [_cgame()], "safe", GROQ0)
    assert out["g1"]["choice"] == 1 and "agreed after reading each other" in out["g1"]["reason"]
    assert seen and ("m1:free", True) in calls


def test_supervisors_that_still_differ_leave_the_game_out_without_a_referee(app, monkeypatch):
    from app.analysis import council
    con = _council_setup(app, "m1:free")
    _groq_cfg(monkeypatch, 0)                             # Groq keeps option 1
    _fake_or(monkeypatch, first=1, cross=1)               # the other keeps option 2
    out, _ = council.apply(con, [_cgame()], "safe", GROQ0)
    assert out["g1"]["choice"] is None and "still disagree" in out["g1"]["reason"]


def test_referee_breaks_a_tie_two_of_three(app, monkeypatch):
    from app.analysis import council
    con = _council_setup(app, "m1:free,m2:free")
    _groq_cfg(monkeypatch, 0)
    calls = _fake_or(monkeypatch, first=1, cross=1, referee=0)
    out, _ = council.apply(con, [_cgame()], "safe", GROQ0)
    assert out["g1"]["choice"] == 0 and "2 of 3" in out["g1"]["reason"]
    assert ("m2:free", False) in calls
    _groq_cfg(monkeypatch, 0)
    _fake_or(monkeypatch, first=1, cross=1, referee=None)
    out, _ = council.apply(_council_setup(app, "m3:free,ref4:free"), [_cgame()], "safe", GROQ0)
    assert out["g1"]["choice"] is None


def test_agreement_after_a_second_look_is_never_high_confidence(app, monkeypatch):
    from app.analysis import council
    con = _council_setup(app, "m1:free")
    monkeypatch.setattr(llm, "config", lambda con: {"key": "k", "model": "m", "on": True})
    monkeypatch.setattr(llm, "_call", lambda cfg, msgs, **k: json.dumps({"games": [{"id": "g1", "choice": 2, "reason": "x", "confidence": "high"}]}))
    _fake_or(monkeypatch, first=1, cross=1)
    out, _ = council.apply(con, [_cgame()], "safe", GROQ0)
    assert out["g1"]["choice"] == 1 and out["g1"]["confidence"] != "high"


def test_council_stops_at_the_daily_cap_and_keeps_groqs_verdict(app, monkeypatch):
    from app import store
    from app.analysis import council
    con = _council_setup(app)
    store.put_blob(con, council._day_key(), "meta", {"n": council.DAILY_CAP})
    calls = []
    monkeypatch.setattr(council, "_call", lambda *a: calls.append(1) or _reply({"g1": 1}))
    out, note = council.apply(con, [_cgame()], "safe", GROQ0)
    assert not calls and out == GROQ0 and "limit" in note


def test_second_supervisor_failure_leaves_groq_alone(app, monkeypatch):
    from app.analysis import council
    con = _council_setup(app, "m1:free")

    def call(cfg, model, msgs):
        raise council.CouncilError("OpenRouter could not be reached")
    monkeypatch.setattr(council, "_call", call)
    out, note = council.apply(con, [_cgame()], "safe", GROQ0)
    assert out == GROQ0 and "Groq alone" in note


def test_supervisor_answers_are_kept_so_a_reload_costs_nothing(app, monkeypatch):
    from app.analysis import council
    con = _council_setup(app, "m1:free")
    _groq_cfg(monkeypatch, 0)
    calls = _fake_or(monkeypatch, first=0)
    council.apply(con, [_cgame()], "safe", GROQ0)
    council.apply(con, [_cgame()], "safe", GROQ0)
    assert len(calls) == 1


def test_council_off_without_key_or_models(app):
    from app.analysis import council
    con = connect(app.config["DB_PATH"])
    llm._ensure(con)
    groq = {"g1": {"choice": 0, "reason": "ok", "confidence": "medium"}}
    assert council.apply(con, [_cgame()], "safe", groq) == (groq, None)


def test_council_settings_page_never_shows_the_key(client):
    r = client.post("/import/council", data={"or_key": "or-secret-123456", "or_models": "a:free, b:free, c:free", "council_on": "1"})
    html = r.get_data(as_text=True)
    assert "Council settings saved" in html and "or-secret-123456" not in html and "ends 3456" in html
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
    assert client.get("/bridge/status?job=j1", headers={"Origin": "http://localhost"}).get_json()["redirect_to"] == "/games/"
    j2 = {**j, "id": "j2", "league_import": False, "stats_job": True, "sr_received": 3}
    bridge._save(con, j2)
    assert client.get("/bridge/status?job=j2", headers={"Origin": "http://localhost"}).get_json()["redirect_to"] == "/quick"


# ---- let the AI look up games Sportradar has no stats for ----

@pytest.mark.stats_required
def test_ai_lookup_route_saves_the_choice_and_needs_groq_on(client, app, loaded, monkeypatch):
    from app import store
    con = connect(app.config["DB_PATH"])
    eid = con.execute("SELECT event_id FROM events WHERE event_id LIKE 'sr:match:%' LIMIT 1").fetchone()[0]
    r = client.post("/ai-lookup", data={"eid": [eid, "junk"]})
    assert r.status_code == 302 and "ai=off" in r.headers["Location"]          # no Groq key in the test
    assert store.get_blob(con, f"ai_ok:{eid.split(':')[-1]}") is None
    store.save_settings(con, groq_key="x" * 20, groq_on=True, groq_research=True)
    r = client.post("/ai-lookup", data={"eid": [eid, "junk"]})
    assert "ai=on" in r.headers["Location"] and store.get_blob(con, f"ai_ok:{eid.split(':')[-1]}")
    assert "ai=none" in client.post("/ai-lookup", data={}).headers["Location"]


@pytest.mark.stats_required
def test_ai_allowed_games_are_no_longer_held_for_stats(client, app, loaded):
    from app import store
    from app.analysis import today
    con = connect(app.config["DB_PATH"])
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert "Waiting for stats" in html and "Let the AI look up the ticked games online instead" in html
    eids = [e[0] for e in con.execute("SELECT event_id FROM events WHERE event_id LIKE 'sr:match:%'")]
    for e in eids:
        store.put_blob(con, f"ai_ok:{e.split(':')[-1]}", "meta", {"ts": 1})
        assert today.ai_allowed(con, e)
    # with the AI allowed but no Groq reply or web notes, nothing is picked on prices alone
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert '<article class="pick' not in html
    assert "found nothing usable online yet" in html


@pytest.mark.stats_required
def test_ai_only_game_is_picked_when_notes_and_a_review_exist_and_is_labelled(client, app, loaded, monkeypatch):
    from app import store
    con = connect(app.config["DB_PATH"])
    store.save_settings(con, groq_key="x" * 20, groq_on=True, groq_research=True)
    for e in con.execute("SELECT event_id FROM events WHERE event_id LIKE 'sr:match:%'").fetchall():
        store.put_blob(con, f"ai_ok:{e[0].split(':')[-1]}", "meta", {"ts": 1})
    monkeypatch.setattr(llm, "research", lambda con, need, cached_only=False: (
        {f["id"]: [{"type": "form", "text": "won the last three", "source": "example"}] for f in need}, None))
    monkeypatch.setattr(llm, "judge", lambda con, facts, mode, task="pick": (
        {f["id"]: {"choice": 0, "reason": "notes support it", "confidence": "medium"} for f in facts}, None))
    html = client.get("/quick?days=3").get_data(as_text=True)
    assert '<article class="pick' in html and "<b>No stats.</b>" in html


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
