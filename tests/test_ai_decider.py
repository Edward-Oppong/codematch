"""The AI is the final decider: what it reads (what each bet means, the stats, the numbers) and what the checker lets through."""
import json
import time
from pathlib import Path

import pytest

from app import store
from app.analysis import dossier, guide, llm, record, strength
from app.db import connect
from app.routes import simple
from app.sources.sportybet import importer
from conftest import future

HERE = Path(__file__).parent / "fixtures"


def _load(con, name):
    for line in (HERE / name).read_text(encoding="utf-8").splitlines():
        o = json.loads(line)
        body = o["response"] if "request" in o and "/gismo/" in o["request"] else o.get("response", o)
        importer.import_text(con, json.dumps(body))


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


@pytest.fixture
def stats(con):
    _load(con, "coventry_chelsea_stats.jsonl")
    _load(con, "nba_clippers_memphis.jsonl")
    return con


# ---- what each bet means ----

def test_sportybets_rules_are_saved_with_the_game(con, arsenal):
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": future(arsenal, 5)}))
    kinds = {str(m["id"]) for m in arsenal["markets"] if m.get("marketGuide")}
    got = guide.rules(con, "fb")
    assert kinds and set(got) == kinds and all(0 < len(r) <= guide.MAX_RULE for r in got.values())


def test_a_rule_is_plain_text_only():
    assert "<" not in guide.clean_rule("<b>Win</b> {x} `y`") and "{" not in guide.clean_rule("{x}")
    long = guide.clean_rule("First part ends here. " + "word " * 200)
    assert long == "First part ends here."


def test_a_bet_is_explained_by_the_app_or_by_sportybets_rule(con, arsenal):
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": future(arsenal, 5)}))
    text, own = guide.wins_when(con, {"label": "Total: Over 2.5", "mid": "18", "spec": "total=2.5", "odesc": "Over 2.5"}, "Arsenal", "Leeds")
    assert own and "3 or more goals" in text
    mid = next(str(m["id"]) for m in arsenal["markets"] if "Assist" in m["name"] and m.get("marketGuide"))
    text, own = guide.wins_when(con, {"label": "Team Assists: Arsenal 1+", "mid": mid, "spec": "", "odesc": "Arsenal 1+", "raw": True}, "Arsenal", "Leeds")
    assert not own and "Arsenal 1+" in text and "The rule:" in text
    assert guide.wins_when(con, {"label": "New: X", "mid": "999999", "raw": True}, "A", "B") == (None, False)


def test_how_options_relate_comes_from_the_scores():
    o = lambda d, t: {"label": f"Total: {d}", "mid": "18", "spec": f"total={t}", "odesc": d}
    said = guide.relations([o("Over 1.5", 1.5), o("Over 2.5", 2.5), o("Under 1.5", 1.5)])
    assert "Option 1 is safe whenever option 2 wins." in said and "Options 1 and 3 can never both win." in said
    assert guide.relations([{"label": "x", "raw": True}, o("Over 1.5", 1.5)]) == []


def test_the_refund_is_said_exactly(client, arsenal, con):
    from app.analysis import words
    m = next(m for m in arsenal["markets"] if m["name"] == "1st Half - Handicap" and m["specifier"] == "hcp=0")
    said = words.say("1H Asian Handicap: Home (0)", "Arsenal", "Leeds", {"mid": m["id"], "spec": "hcp=0", "odesc": "Home (0)"}, False)
    assert said == "Arsenal to win in the first half (stake back on a draw)"


# ---- the stats sheet ----

def test_a_football_sheet_holds_both_teams(stats):
    d = dossier.build(stats, "Coventry City", "Chelsea", "sr:sport:1", "sr:match:72221518", want={"halves", "corners"})
    assert d["found"] and set(d["home"]) >= {"last_results_newest_last", "table", "goals_scored_per_game", "scored_per_home_game"}
    assert d["home"]["table"]["played"] and "scored_per_away_game" in d["away"] and "first_half_scored_and_conceded" in d["home"]
    assert len(json.dumps(d)) < 2500


def test_a_basketball_sheet_talks_points(stats):
    d = dossier.build(stats, "LA Clippers", "Memphis Grizzlies", "sr:sport:2", "sr:match:73720072")
    assert d["found"] and d["home"]["points_per_game"] > 90 and d["away"]["allowed_per_game"] > 90 and "goals_scored_per_game" not in d["home"]


def test_a_game_without_stats_says_so(con):
    d = dossier.build(con, "Nowhere", "Nobody", "sr:sport:1", "sr:match:1")
    assert d["found"] is False and not d.get("home") and not d.get("away")


def test_the_odds_are_read_into_a_picture(con, arsenal):
    ev = future(arsenal, 5)
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": ev}))
    p = dossier.picture(con, ev["eventId"], "sr:sport:1")
    assert abs(p["home_win_pct"] + p["draw_pct"] + p["away_win_pct"] - 100) <= 2 and p["home_win_pct"] > 60
    assert 0 < p["expected_goals_away"] < p["expected_goals_home"] and len(p["likeliest_scores"]) == 3


# ---- strength ----

def test_strength_rewards_winning_and_starts_level():
    r = strength.ratings([(1, 1, 2, 3, 0), (2, 2, 1, 0, 2), (3, 1, 3, 1, 1)])
    assert r[1][0] > 1500 > r[2][0] and r[1][1] == 3 and abs(sum(v for v, _ in r.values()) - 4500) < 1e-6
    beat_strong = strength.ratings([(1, 1, 2, 5, 0), (2, 2, 3, 0, 5), (3, 4, 1, 1, 0)])
    beat_weak = strength.ratings([(1, 1, 2, 5, 0), (2, 2, 3, 0, 5), (3, 4, 2, 1, 0)])
    assert beat_strong[4][0] > beat_weak[4][0]


def test_strength_needs_a_few_games(con):
    strength.save(con, "9", [(i, 1, 2, 1, 0) for i in range(4)])
    assert strength.of(con, 1) is None
    strength.save(con, "9", [(i, 1, 2, 1, 0) for i in range(6)])
    assert strength.of(con, 1)["rank"] == 1 and strength.of(con, 2)["of"] == 2 and strength.of(con, None) is None


# ---- the checker ----

SHEET = {"match": "Coventry v Chelsea", "tournament": "Premier League", "stats": {"found": True, "home": {"last_results_newest_last": "LWLWLLD", "goals": 1.06}},
         "options": [{"bet": "Fewer than 4 goals", "odds": 1.2, "chance_pct": 69.7, "cost": 0.9}, {"bet": "Coventry to win", "odds": 1.43, "chance_pct": 69.0, "cost": 1.3}]}


@pytest.mark.parametrize("reason", ["Coventry score 1.06 a game and the odds of 1.2 cost only 0.9.", "Coventry lost 4 of their last 7.", "It wins in 70 of 100.", "The cheapest bet here."])
def test_a_reason_from_the_sheet_stands(reason):
    assert llm.unfounded(reason, SHEET) is None


@pytest.mark.parametrize("reason,says", [("Chelsea won 9 of 12.", "number"), ("Their striker is injured.", "injur"), ("This is guaranteed.", "promises"), ("Fair odds are 1.95.", "1.95")])
def test_a_reason_from_outside_the_sheet_is_thrown_out(reason, says):
    assert says in llm.unfounded(reason, SHEET)
    assert llm._trust_rules({"choice": 0, "reason": reason, "confidence": "medium"}, SHEET, "cost") is None


def test_a_game_without_stats_is_never_left_out():
    bare = {**SHEET, "stats": {"found": False}, "odds_say": {"home_win_pct": 60}}
    v = {"choice": None, "reason": "Weak at home.", "confidence": "high"}
    assert llm._trust_rules(v, bare, "cost") is None and llm._trust_rules(v, SHEET, "cost")["choice"] is None


def test_the_ai_may_choose_a_dearer_less_likely_option_on_the_list():
    s = {**SHEET, "options": [SHEET["options"][0], {"bet": "x", "odds": 1.61, "chance_pct": 47.5, "cost": 1.3}]}
    assert llm._trust_rules({"choice": 1, "reason": "Fits better.", "confidence": "medium"}, s, "cost")["choice"] == 1


# ---- one request, the free limit, the model ----

def test_the_retired_model_is_replaced(con):
    store.save_settings(con, groq_key="k", groq_model="llama-3.3-70b-versatile")
    assert llm.config(con)["model"] == llm.DEFAULT_MODEL == "openai/gpt-oss-120b"


def test_a_full_request_fits_the_free_limit():
    game = {"id": "sr:match:1", "options": [{"bet": "x" * 2600}]}                      # bigger than any real sheet tried (2,243 characters)
    m = llm.messages([game] * llm.BATCH, "cost", "pick")
    assert sum(len(x["content"]) for x in m) / 3 + llm.MAX_TOKENS < 8000


@pytest.mark.strong
def test_the_sheet_the_ai_gets(client, app, con, arsenal, monkeypatch):
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": future(arsenal, 5)}))
    store.save_settings(con, groq_key="k", groq_on=True)
    seen = []

    def call(cfg, msgs, **k):
        g = json.loads(msgs[1]["content"])["games"]
        seen.extend(g)
        return json.dumps({"games": [{"id": x["id"], "choice": 2, "reason": "Fits the numbers better.", "confidence": "medium"} for x in g]})
    monkeypatch.setattr(llm, "_call", call)
    html = client.get("/quick").get_data(as_text=True)
    s = seen[0]
    assert s["odds_say"]["home_win_pct"] and "found" in s["stats"] and len(s["options"]) >= 6
    assert all({"option", "bet", "odds", "chance_pct", "cost"} <= set(o) and "label" not in o for o in s["options"])
    costs = [o["cost"] for o in s["options"]]
    assert costs == sorted(costs) and len({o["type"] for o in s["options"]}) == len(costs) and "Combo" in {o["type"] for o in s["options"]}
    assert not {"Players", "Team stats", "By the minute"} & {o["type"] for o in s["options"]}          # no score can say how those ended (31 Dec 2026)
    assert "Chosen by the AI" in html and "first pick was" in html
    row = con.execute("SELECT * FROM llm_log ORDER BY ts DESC").fetchone()
    assert row["choice_odds"] == s["options"][1]["odds"] and row["first_odds"] == s["options"][0]["odds"] and row["choice_prob"] and row["first_prob"]


def test_every_good_game_goes_to_the_ai_once_and_none_is_put_in_to_fill_up(con, monkeypatch):
    games = [{"event_id": f"g{i}"} for i in range(75)]
    monkeypatch.setattr(simple.choice, "plan", lambda g, mode, f: (g, 0))
    monkeypatch.setattr(simple, "_facts", lambda con, g, opts, bb: {"id": g["event_id"]})
    asked = []

    def ask(sheets):
        asked.append([s["id"] for s in sheets])
        return {s["id"]: {"choice": None if s["id"] in ("g0", "g1") else 0} for s in sheets}, None
    plan, dear, sheets, verdicts, _ = simple.decide(con, "fb", "cost", [(g, []) for g in games], {}, ask)
    assert len(asked) == 1 and len(asked[0]) == len(plan) == len(sheets) == 75 and sum(v["choice"] == 0 for v in verdicts.values()) == 73 and dear == 0


# ---- did the AI do better than the system? ----

def test_the_money_back_of_both_is_compared(con, monkeypatch):
    from app.analysis import settle
    for i, (home, away) in enumerate((("A", "B"), ("C", "D"))):
        con.execute("INSERT INTO events(event_id, home, away, sport_id, start_ms) VALUES(?,?,?,?,?)", (f"e{i}", home, away, "sr:sport:1", 1))
        for lab in ("X: 1", "Y: 1"):
            con.execute("INSERT INTO picks(event_id, label, mid, spec, odesc) VALUES(?,?,?,?,?)", (f"e{i}", lab, "1", "", lab))
        g = {"id": f"e{i}", "options": [{"bet": "x", "label": "X: 1", "odds": 1.5, "chance_pct": 65}, {"bet": "y", "label": "Y: 1", "odds": 2.0, "chance_pct": 49}]}
        llm._log(con, g, "cost", "m", {"choice": 1, "reason": "", "confidence": "medium"})
    monkeypatch.setattr(settle, "leg_status", lambda leg, r, periods=None: "won" if (leg["pick"] == "X: 1") == (leg["match"] == "A v B") else "lost")
    b = record.groq_scorecard(con)["back"]
    assert b == {"system": 75.0, "ai": 100.0, "games": 2, "ai_games": 2}
