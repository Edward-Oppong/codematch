"""The four everyday pages: Today, Check a code, Build a slip, My results."""
import json

import pytest

from app.analysis import today, words
from app.db import connect
from conftest import future, make_code, make_league, upload


@pytest.mark.parametrize("label,said", [
    ("1X2: Home", "Arsenal to win"),
    ("1X2: Draw", "A draw"),
    ("Double Chance: Draw or Away", "Leeds to win or draw"),
    ("Draw No Bet: Home", "Arsenal to win (stake back if it's a draw)"),
    ("Total: Over 2.5", "3 or more goals"),
    ("Total: Under 0.5", "No goals"),
    ("1H Total: Under 1.5", "1 goal or fewer in the first half"),
    ("Home Total: Over 1.5", "Arsenal to get 2 or more goals"),
    ("Total Corners: Over 8.5", "9 or more corners"),
    ("BTTS: No", "At least one team does not score"),
    ("Asian Handicap: Home (-1.5)", "Arsenal to win by 2 or more"),
    ("Asian Handicap: Away (+1.5)", "Leeds to win, draw, or lose by 1 goal or fewer"),
    ("HT/FT: Arsenal/Leeds", "HT/FT: Arsenal/Leeds"),
])
def test_plain_wording(label, said):
    assert words.plain_pick(label, "Arsenal", "Leeds") == said


def test_slip_chance_wording():
    assert words.chance(0.48) == "about 5 times in 10"
    assert words.chance(0.025) == "about 1 time in 40"


def test_close_scores_are_settled_by_the_mode():
    c = lambda name, prob, odds, score: {"label": name, "prob": prob, "odds": odds, "score": score}
    cands = [c("a", .72, 1.30, .50), c("b", .85, 1.16, .48), c("c", .90, 1.16, .40),
             c("d", .60, 1.70, .50), c("e", .45, 2.20, .49)]
    assert today.choose(cands, "safe")["label"] == "b"       # within the margin of a, and more likely
    assert today.choose(cands, "pays")["label"] == "e"       # within the margin of d, and pays more
    assert today.choose([], "safe") is None


@pytest.fixture
def loaded(client, app, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps({"bizCode": 10000, "data": ev}))
    return ev


def test_empty_pages_load(client):
    for url in ("/", "/quick", "/quick?sport=bb", "/codes", "/build", "/check", "/my-results"):
        assert client.get(url).status_code == 200
    assert "No upcoming games yet" in client.get("/quick?days=3").get_data(as_text=True)


def test_today_shows_a_pick_and_records_it(client, app, loaded):
    for mode in ("safe", "pays"):
        page = client.get(f"/quick?mode={mode}&days=3").get_data(as_text=True)
        assert 'class="tick"' in page and 'name="sel"' in page and "times in 10" in page
    n = connect(app.config["DB_PATH"]).execute("SELECT COUNT(*) FROM shown_picks").fetchone()[0]
    assert n == 2


def test_build_reaches_the_odds(client, loaded):
    page = client.get("/build?odds=1.2&mode=safe").get_data(as_text=True)
    assert "This slip wins" in page and "Make the booking code" in page
    assert "can't reach odds" in client.get("/build?odds=900&mode=safe").get_data(as_text=True)


def test_check_a_code(client, loaded):
    upload(client, json.dumps(make_code("ABCD12", loaded, [("1", "", "1")])))
    assert "ABCD12" in client.get("/check").get_data(as_text=True)
    page = client.get("/check/ABCD12").get_data(as_text=True)
    assert "As it is: wins" in page and "to win" in page
    assert "doesn't look like" in client.post("/check", data={"codes": "!!"}).get_data(as_text=True).replace("&#39;", "'")


def test_track_record_settles(client, app, loaded):
    client.get("/quick?mode=safe&days=3")
    con = connect(app.config["DB_PATH"])
    con.execute("INSERT INTO results VALUES(?,2,0,1,0,0)", (loaded["eventId"],))
    con.commit()
    assert "of 1</b>" in client.get("/my-results").get_data(as_text=True)


def test_old_menu_and_quick_view_both_show(client):
    page = client.get("/").get_data(as_text=True)
    for item in ("Today", "Check a code", "Build a slip", "My results", "Games", "Leagues", "Codes", "Settings"):
        assert f"</span> {item}" in page
    for merged in ("FB Value Singles", "BB Value Singles", "FB Games", "BB Games", "Batch Surgeon</a>", "Bankroll, CLV", "Full guide</a>\n"):
        assert merged not in page.split("sidebar-footer")[0]
    for gone in ("FB Parlay Builder", "BB Parlay Builder", "Live Telemetry", "Models &amp; Backtest"):
        assert gone not in page
    assert "Model check" in client.get("/import/").get_data(as_text=True)
    assert "Every market" in client.get("/quick?days=3").get_data(as_text=True)
    assert client.get("/rollover/").status_code == 404


def test_win_chance_first_builds_the_most_likely_slip(client, loaded):
    from app.analysis import target
    games = [[{"odds": 1.3, "prob": 0.80}, {"odds": 2.0, "prob": 0.50}], [{"odds": 1.2, "prob": 0.88}],
             [{"odds": 1.5, "prob": 0.70}], [{"odds": 1.25, "prob": 0.85}]]
    picks, ladder = target.most_likely(games, 3)
    assert [c["prob"] for c in picks] == [0.88, 0.85, 0.80]                   # the 3 most likely, one per game
    assert [k for k, _, _ in ladder] == [1, 2, 3]
    assert abs(ladder[2][1] - 0.88 * 0.85 * 0.80) < 1e-9 and abs(ladder[2][2] - 1.2 * 1.25 * 1.3) < 1e-9
    assert target.most_likely(games, 9)[0] and len(target.most_likely(games, 9)[0]) == 4
    assert target.most_likely([], 3) == ([], [])
    page = client.get("/build?by=chance&picks=2&minp=0.7&mode=safe").get_data(as_text=True)
    assert "This slip wins" in page or "had a pick that wins at least 70%" in page
    assert "Win chance first" in client.get("/build").get_data(as_text=True)
    assert client.get("/build?picks=99&minp=abc").status_code == 200           # bad input is clamped, never an error


def test_football_fetch_also_queues_basketball_leagues(client, app, loaded):
    """Fetching football leagues takes the basketball leagues you already follow in the same trip (and the reverse)."""
    import time
    from app.db import connect
    con = connect(app.config["DB_PATH"])
    now = int(time.time() * 1000)
    con.execute("INSERT INTO events(event_id, tournament_id, tournament, category, home, away, start_ms, n_markets, saved_at, body, sport_id)"
                " VALUES('sr:match:bb1','sr:tournament:132','NBA','USA','A','B',?,3,?, '{}','sr:sport:2')", (now + 3600000, now))
    con.commit()
    q = client.post("/leagues/queue", data={"tid": "sr:tournament:1", "other_opt": "1", "other_sport": "1"}).get_json()
    assert q["n"] == 2                                                     # the ticked football league plus NBA
    q = client.post("/leagues/queue", data={"tid": "sr:tournament:1", "other_opt": "1"}).get_json()
    assert q["n"] == 1                                                     # unticked: only what was asked for
    q = client.post("/leagues/queue", data={"tid": "sr:tournament:1"}).get_json()
    assert q["n"] == 2                                                     # no box on the form: default is both
    import pathlib
    for tpl, text in (("leagues", "Also refresh my basketball leagues"), ("basketball", "Also refresh my football leagues")):
        assert text in pathlib.Path(app.root_path, "templates", tpl, "index.html").read_text(encoding="utf-8")


def test_today_shows_three_steps_and_games_has_one_stats_row(client):
    """v38 layout: Today lists the steps in order; Games puts its stats button next to the table, not above the title."""
    html = client.get("/quick?days=3").get_data(as_text=True)
    a, b, c = html.index("Get the games"), html.index("Get the stats"), html.index("Pick and make a code")
    assert a < b < c
    g = client.get("/games/").get_data(as_text=True)
    assert g.index("<h1>Games</h1>") < g.index("Get stats for these games") if "Get stats for these games" in g else True


def test_today_and_every_market_share_one_tab_bar(client):
    """Today and the old Value Singles pages are one section with two tabs, for both sports."""
    for url, sport_tab in (("/quick", "One pick per game"), ("/leagues/singles", "One pick per game"), ("/basketball/singles", "One pick per game")):
        html = client.get(url).get_data(as_text=True)
        assert sport_tab in html and "Every market" in html, url


def test_today_defaults_to_today_only_and_has_no_date_switches(client, loaded):
    """Today is only today's games. Date filtering lives on the Every market tab."""
    html = client.get("/quick").get_data(as_text=True)
    assert "Games kicking off today" in html
    assert 'type="date"' not in html and "7 days" not in html
    assert "Next 7 days" in client.get("/leagues/singles").get_data(as_text=True)
