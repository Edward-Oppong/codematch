"""Real SportyBet and Sportradar answers (27 Dec 2026): LA Clippers v Memphis, and the stats of Coventry v Chelsea."""
import copy
import json
import os
import time

import pytest

from app import store
from app.analysis import basketball, basketball_model as bm, choice, features, today
from app.db import _clear_wrong_team_stats, get_db
from app.routes.bridge import _sr_add_for_event
from app.sources.sportradar import parser
from app.sources.sportybet import importer

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def answers(name):
    with open(os.path.join(FIX, name + ".jsonl"), encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


@pytest.fixture(scope="module")
def nba():
    return answers("nba_clippers_memphis")


@pytest.fixture(scope="module")
def cov():
    return answers("coventry_chelsea_stats")


def pick(answers_, tail):
    return next(a for a in answers_ if a.get("queryUrl", "").endswith(tail))


def save_game(con, ev, tid="sr:tournament:132", name="NBA", sport="sr:sport:2"):
    ev = copy.deepcopy(ev)
    ev["estimateStartTime"] = int(time.time() * 1000) + 5 * 3600000
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": [{"id": tid, "name": name, "sportId": sport, "events": [ev]}]}))


# ---------- the right team ----------

def test_stats_are_asked_for_with_sportybets_own_team_numbers(app, nba, cov):
    with app.app_context():
        con = get_db()
        for ans, tail, home, away in ((nba, "stats_match_stats/73720072", 3425, 3415), (cov, "stats_match_stats/72221518", 11, 38)):
            urls = [r["url"] for r in _sr_add_for_event(con, json.dumps(pick(ans, tail)), {"requests": []})]
            assert any(u.endswith(f"/stats_team_lastx/{home}") for u in urls)
            assert any(u.endswith(f"/stats_team_lastx/{away}") for u in urls)
            assert any(u.endswith(f"/stats_team_versusrecent/{home}/{away}") for u in urls)
            assert any("/stats_season_tables/" in u for u in urls)
            assert not any("/19567" in u or "/52706" in u or "/4872" in u or "/4870" in u for u in urls)
        assert nba[0]["data"]["homeTeamId"] == "sr:competitor:3425"      # the same number SportyBet uses


def test_basketball_also_asks_for_the_season_points(app, nba):
    with app.app_context():
        urls = [r["url"] for r in _sr_add_for_event(get_db(), json.dumps(pick(nba, "stats_match_stats/73720072")), {"requests": []})]
        assert any(u.endswith("/stats_season_uniqueteamstats/142074") for u in urls)


def test_another_teams_results_are_left_out(app, nba):
    with app.app_context():
        con = get_db()
        match = copy.deepcopy(pick(nba, "stats_match_stats/73720072"))
        importer.import_text(con, json.dumps(match))
        wrong = copy.deepcopy(pick(nba, "lastx/52706"))                   # Croatia's under 20 side under Memphis's number
        wrong["doc"][0]["data"]["team"]["_id"] = 3415
        msgs = importer.import_text(con, json.dumps(wrong))
        assert any("wrong team" in str(m) and "Croatia" in str(m) for m in msgs)
        assert not con.execute("SELECT 1 FROM team_form_cache").fetchone()
        importer.import_text(con, json.dumps(pick(nba, "lastx/3415")))
        assert con.execute("SELECT team_name FROM team_form_cache WHERE team_id=3415").fetchone()[0] == "Memphis"


def test_a_match_answer_about_other_teams_is_left_out(app, nba):
    with app.app_context():
        con = get_db()
        save_game(con, nba[0]["data"])
        match = copy.deepcopy(pick(nba, "stats_match_stats/73720072"))
        match["doc"][0]["data"]["match"]["teams"]["home"]["uid"] = 9999
        msgs = importer.import_text(con, json.dumps(match))
        assert any("Left out" in str(m) for m in msgs)
        assert features.match_team_ids(con, "sr:match:73720072") == (None, None)


def test_the_real_game_gets_its_own_teams(app, nba):
    with app.app_context():
        con = get_db()
        save_game(con, nba[0]["data"])
        for a in nba[1:]:
            importer.import_text(con, json.dumps(a))
        c = features.sportradar_match_context(con, "LA Clippers", "Memphis Grizzlies", sport_id="sr:sport:2", event_id="sr:match:73720072")
        assert (c["home"]["team_name"], c["away"]["team_name"]) == ("LA Clippers", "Memphis")
        assert c["home"]["n_recent"] == c["away"]["n_recent"] == 10
        assert c["home"]["season_stats"]["points_scored_avg"] == pytest.approx(108.34)
        assert (c["home"]["standing"]["won"], c["home"]["standing"]["lost"]) == (6, 23)
        assert c["home"]["standing"]["gd"] is None                        # the NBA table has no points difference
        assert c["home"]["standing"]["pos"] == 28                         # the whole league, not the division
        now = int(time.time() * 1000)
        (g, cands), = today.games_with_candidates(con, "bb", now, now + 86400000, families=choice.FAMILIES["bb"])
        assert any(x["basis"] == "prices and stats" for x in cands)
        assert not any(abs(x["adjusted"] - x["prob"]) > 0.15 for x in cands)


def test_wrong_stats_saved_by_older_versions_are_cleared_once(app, nba):
    with app.app_context():
        con = get_db()
        old = parser.parse_match_stats(pick(nba, "stats_match_stats/73720072"))
        old["home"]["team_id"], old["away"]["team_id"] = 19567, 52706
        store.put_blob(con, "sr_match:73720072", "meta", old)
        con.execute("INSERT INTO team_form_cache(team_id, team_name, fetched_at) VALUES(52706, 'Croatia', ?)", (int(time.time()),))
        con.execute("DELETE FROM blobs WHERE key='fix_team_numbers'")
        _clear_wrong_team_stats(con)
        assert not con.execute("SELECT 1 FROM team_form_cache").fetchone()
        assert features.match_team_ids(con, "sr:match:73720072") == (3425, 3415)
        con.execute("INSERT INTO team_form_cache(team_id, team_name, fetched_at) VALUES(3415, 'Memphis', ?)", (int(time.time()),))
        _clear_wrong_team_stats(con)                                       # the second start leaves new stats alone
        assert con.execute("SELECT 1 FROM team_form_cache").fetchone()


# ---------- results read from the right side ----------

def test_away_results_are_read_from_the_away_side(nba, cov):
    by_date = lambda ans, tail: {m["date_iso"]: m for m in parser.parse_team_lastx(pick(ans, tail))["matches"]}
    clip = by_date(nba, "lastx/3425")
    assert (clip["2026-12-19"]["is_home"], clip["2026-12-19"]["gf"], clip["2026-12-19"]["ga"], clip["2026-12-19"]["result"]) == (False, 106, 117, "L")
    assert (clip["2026-12-02"]["gf"], clip["2026-12-02"]["ga"], clip["2026-12-02"]["result"]) == (104, 94, "W")     # won at Phoenix
    assert (clip["2026-12-14"]["gf"], clip["2026-12-14"]["ga"]) == (106, 111)                                         # overtime counts
    for ans, tail, uid in ((nba, "lastx/3425", 3425), (nba, "lastx/3415", 3415), (cov, "lastx/11", 11), (cov, "lastx/38", 38)):
        for m in parser.parse_team_lastx(pick(ans, tail))["matches"]:
            if m["gf"] != m["ga"]:
                assert (m["result"] == "W") == (m["gf"] > m["ga"]), m


def test_a_match_without_a_score_is_not_nil_nil(cov):
    a = copy.deepcopy(pick(cov, "lastx/11"))
    n = len(parser.parse_team_lastx(a)["matches"])
    a["doc"][0]["data"]["matches"][0]["periods"] = {}
    assert len(parser.parse_team_lastx(a)["matches"]) == n - 1


def test_old_meetings_do_not_count(app, cov):
    with app.app_context():
        con = get_db()
        for a in cov:
            importer.import_text(con, json.dumps(a))
        ask = lambda: features.sportradar_match_context(con, "Coventry City", "Chelsea", sport_id="sr:sport:1", event_id="sr:match:72221518")
        c = ask()
        assert c["home"]["team_name"] == "Coventry" and c["h2h_summary"] is None and c["h2h_rates"] is None      # last met in 2009
        r = con.execute("SELECT pair_key, matches_json FROM h2h_cache").fetchone()
        ms = json.loads(r["matches_json"])
        ms[-1]["date_iso"] = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 90 * 86400))
        con.execute("UPDATE h2h_cache SET matches_json=?", (json.dumps(ms),))
        c = ask()
        assert c["h2h_summary"]["total"] == 1 and c["h2h_rates"]["avg_goals"] == ms[-1]["home_goals"] + ms[-1]["away_goals"]


# ---------- basketball markets and maths ----------

def test_side_bets_never_pass_for_points(nba):
    ev = nba[0]["data"]
    names = (ev["homeTeamName"], ev["awayTeamName"])
    side = ("total points (incl", "3 Pts", "2 Pts", "3-point", "Free Throws", "consecutive", "Lowest scoring", "Assists", "Rebounds")
    seen = 0
    for m in ev["markets"]:
        if any(s in m["desc"] for s in side):
            seen += 1
            assert all(basketball.classify_outcome(m["id"], m.get("specifier") or "", o["desc"], names, m["desc"]) is None for o in m["outcomes"]), m["desc"]
    assert seen > 40
    good = basketball._on_the_score
    assert good("1st quarter - home over/under") and good("over/under (incl. overtime) 209.5") and good("2nd half - asian handicap")
    assert not good("lopez, brook total points (incl. overtime)") and not good("3 pts made total (incl. ot)")


def _fit(ev):
    priced = {}
    for v in store._priced_by_family(ev).values():
        priced.update(v)
    return priced, bm.fit_event([{"label": k, "prob": v["prob"], "odds": v["odds"]} for k, v in priced.items()])


def test_the_model_agrees_with_the_lines_of_a_real_game(nba):
    priced, fit = _fit(nba[0]["data"])
    assert fit["mu_total"] == pytest.approx(222, abs=1.5)                  # it read 129 when side bets counted as points
    gaps = {k: abs(q - v["prob"]) for k, v in priced.items() if (q := bm.predict_label(fit, k)) is not None}
    assert len(gaps) > 300 and max(gaps.values()) < 0.09 and sum(gaps.values()) / len(gaps) < 0.03


def test_the_favourite_counts_in_1x2_and_draw_no_bet(nba):
    _, fit = _fit(nba[0]["data"])
    for m in ("1X2", "Draw No Bet", "1H 1X2", "4Q 1X2"):
        assert bm.predict_label(fit, f"{m}: Away") > bm.predict_label(fit, f"{m}: Home") + 0.15
    assert sum(bm.predict_label(fit, f"1X2: {s}") for s in ("Home", "Draw", "Away")) == pytest.approx(1)
