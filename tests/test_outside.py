"""What the app fetches by itself (Eddie, 29 Dec 2026): other bookmakers' prices, corners and cards, and our own goal log."""
import datetime
import io
import json
import time
import urllib.error

import pytest

from app import store
from app.analysis import counts, goal_log, llm, names, outside, ranking, record
from app.db import connect
from app.routes import simple
from app.sources.sportradar import parser
from test_bet_types import _find, _put
from conftest import future
from test_workflow import Button, _days, _moved  # noqa: F401
from test_calendar import HERE, calendar, listed
from test_strong_picks import game

pytestmark = pytest.mark.strong


@pytest.fixture
def con(app):
    return connect(app.config["DB_PATH"])


# ---- names ----

@pytest.mark.parametrize("a,b", [("Manchester United", "Man United"), ("Wolverhampton Wanderers", "Wolves"), ("Nottingham Forest", "Nott'm Forest"), ("Queens Park Rangers", "QPR"),
                                 ("Borussia Monchengladbach", "M'gladbach"), ("Atletico Madrid", "Ath Madrid"), ("1. FC K\u00f6ln", "FC Koln"), ("LA Clippers", "Los Angeles Clippers"),
                                 ("Brighton", "Brighton and Hove Albion"), ("Paris Saint-Germain", "Paris Saint Germain")])
def test_the_same_team_under_two_names(a, b):
    assert names.alike(a, b) >= 0.8


def test_a_game_is_matched_on_both_teams_or_not_at_all():
    others = [("Manchester City", "Leeds"), ("Man United", "Leeds United"), ("Arsenal", "Chelsea")]
    assert names.same_game("Manchester United", "Leeds United", others) == 1
    assert names.same_game("Everton", "Fulham", others) is None and names.same_game("Arsenal", "Fulham", others) is None
    assert names.same_game("Arsenal", "Chelsea", [("Arsenal", "Chelsea"), ("Arsenal", "Chelsea")]) is None          # two that fit: neither


def test_players_are_known_by_initial_and_last_name():
    assert {names.player(x) for x in ("Haaland, Erling (Manchester City)", "Erling Haaland", "E.Haaland")} == {"e haaland"}


# ---- the outside price ----

def test_the_cut_is_taken_out():
    p = outside.fair([1.43, 4.5, 7.0])
    assert abs(sum(p) - 1) < 1e-6 and p[0] < 1 / 1.43 and p[2] < 1 / 7.0
    assert outside.fair([1.0, 5]) is None and outside.fair([3.0, 3.0]) is None


def _event(home="Arsenal", away="Leeds", at=None, h2h=(1.45, 4.8, 7.5), total=(2.5, 1.85, 2.02), spread=(-1.0, 1.75, 2.15), books=("pinnacle",)):
    when = datetime.datetime.fromtimestamp((at or time.time() * 1000) / 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    m = [{"key": "h2h", "outcomes": [{"name": home, "price": h2h[0]}, {"name": "Draw", "price": h2h[1]}, {"name": away, "price": h2h[2]}]},
         {"key": "totals", "outcomes": [{"name": "Over", "price": total[1], "point": total[0]}, {"name": "Under", "price": total[2], "point": total[0]}]},
         {"key": "spreads", "outcomes": [{"name": home, "price": spread[1], "point": spread[0]}, {"name": away, "price": spread[2], "point": -spread[0]}]}]
    return {"home_team": home, "away_team": away, "commence_time": when, "bookmakers": [{"key": b, "markets": m} for b in books]}


class Api:
    """The Odds API, as its documentation describes it."""
    def __init__(self, events, left=500):
        self.events, self.left, self.calls = events, left, []

    def __call__(self, req, timeout=0):
        self.calls.append(req.full_url)
        body = [{"key": "soccer_epl"}, {"key": "basketball_nba"}] if "/odds/" not in req.full_url else self.events
        if "/odds/" in req.full_url:
            self.left -= 3
        r = io.BytesIO(json.dumps(body).encode())
        r.headers = {"x-requests-remaining": str(self.left)}
        return r

    @property
    def paid(self):
        return [u for u in self.calls if "/odds/" in u]


@pytest.fixture
def api(con, arsenal, monkeypatch):
    ev = future(arsenal, 30)
    from app.sources.sportybet import importer
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": game(ev, 1)}))
    store.save_settings(con, odds_key="secret-odds-key")
    a = Api([_event(at=ev["estimateStartTime"])])
    monkeypatch.setattr(outside.urllib.request, "urlopen", a)
    return a


def _span():
    now = int(time.time() * 1000)
    return now, now + 5 * 86400000


def test_one_league_costs_one_request_and_is_kept(con, api):
    said = outside.fetch(con, "fb", *_span())
    assert "1 game compared" in said and "497 credits left" in said and len(api.paid) == 1 and "regions=eu" in api.paid[0]
    assert outside.fetch(con, "fb", *_span()) is None and len(api.paid) == 1
    assert "secret-odds-key" not in " ".join(str(tuple(r)) for r in con.execute("SELECT * FROM activity")) + said


def test_the_outside_chance_replaces_sportybets_own(con, api):
    before = {c["label"]: c for c in _find(con, minp=60.0)[0][1]}
    outside.fetch(con, "fb", *_span())
    after = {c["label"]: c for c in _find(con, minp=60.0)[0][1]}
    home, p = after["1X2: Home"], outside.fair([1.45, 4.8, 7.5])
    assert home["prob"] == pytest.approx(p[0]) and home["cost"] == pytest.approx(100 * (1 - p[0] * home["odds"])) and home["own_prob"] == before["1X2: Home"]["prob"]
    prices = outside._load(con, ["sr:match:1"])["sr:match:1"]
    assert outside.chance(prices, {"mid": "10", "odesc": "Home or Draw"}, False)[0] == pytest.approx(p[0] + p[1])
    o = outside.fair([1.85, 2.02])
    assert after["Total: Over 2.5"]["prob"] == pytest.approx(o[0]) and "outside" not in after["Total: Under 4"]            # no outside price for that line
    dnb = {"mid": "11", "odesc": "Home", "prob": 0.69, "push": 0.19, "odds": 1.13}
    got = outside._compare(outside._load(con, ["sr:match:1"])["sr:match:1"], dnb, False)
    assert got[0] == pytest.approx(0.81 * p[0] / (p[0] + p[2])) and got[1] < 100


def test_a_handicap_is_read_from_the_side_of_the_home_team(con, api):
    outside.fetch(con, "fb", *_span())
    prices, h = outside._load(con, ["sr:match:1"])["sr:match:1"], outside.fair([1.75, 2.15])
    ask = lambda pick, spec: outside.chance(prices, {"mid": "16", "odesc": pick, "spec": spec}, False)
    assert ask("Home (-1.0)", "hcp=-1")[0] == pytest.approx(h[0]) and ask("Away (+1.0)", "hcp=-1")[0] == pytest.approx(h[1])
    p = outside.fair([1.45, 4.8, 7.5])
    assert ask("Away (+0.5)", "hcp=-0.5")[0] == pytest.approx(p[1] + p[2]) and ask("Home (-1.25)", "hcp=-1.25") is None and ask("Home (0:1)", "hcp=0:1") is None


def test_basketball_lines(con):
    e = _event("Los Angeles Clippers", "Memphis Grizzlies", h2h=(4.2, 99, 1.25), total=(222.5, 1.9, 1.92), spread=(9.0, 1.9, 1.92))
    e["bookmakers"][0]["markets"][0]["outcomes"].pop(1)
    prices = {(m, l, s): (p, src, 0) for m, l, s, p, _, src in outside.read(e, True)}
    ask = lambda mid, pick, spec="": outside.chance(prices, {"mid": mid, "odesc": pick, "spec": spec}, True)
    assert ask("219", "Away")[0] > 0.74 and ask("225", "Over 222.5", "total=222.5")[0] > 0.5 and ask("223", "Home (+9)", "hcp=9")[0] > 0.5 and ask("225", "Over 230.5", "total=230.5") is None


def test_without_pinnacle_enough_others_are_averaged():
    assert outside.read(_event(books=("a", "b", "c")), False) == []
    rows = outside.read(_event(books=("a", "b", "c", "d")), False)
    assert len(rows) == 7 and rows[0][5] == "the average of 4 bookmakers"


def test_a_price_of_another_game_is_not_believed(con, api):
    api.events = [_event(at=api.events and time.time() * 1000 + 30 * 3600000, h2h=(7.5, 4.8, 1.45))]
    outside.fetch(con, "fb", *_span())
    assert "outside" not in {c["label"]: c for c in _find(con)[0][1]}["1X2: Home"]


def test_one_outside_price_never_serves_two_games(con, api):
    g = dict(con.execute("SELECT event_id, tournament, home, away, start_ms FROM events").fetchone())
    e = _event(at=g["start_ms"])
    assert outside._save(con, [g, {**g, "event_id": "sr:match:2"}], [e], False, int(time.time())) == 0
    assert outside._save(con, [g], [e], False, int(time.time())) == 1


def test_old_prices_say_nothing(con, api):
    outside.fetch(con, "fb", *_span())
    con.execute("UPDATE outside_odds SET at=at-50000")
    assert not any(c.get("outside") for c in _find(con)[0][1])


def test_the_free_credits_are_spread_over_the_month(con, api):
    api.left = 11                                                                       # the free request for the leagues says so
    assert "wait" in outside.fetch(con, "fb", *_span()) and not api.paid
    store.save_settings(con, odds_left=500)
    assert outside._allowance(con) >= outside.DAY_CAP
    for _ in range(200):
        outside._spend(con)
    assert outside._allowance(con) == 0


def test_a_refused_key_is_said_and_never_shown(con, client, monkeypatch, arsenal):
    _put(con, future(arsenal, 30), 1)
    store.save_settings(con, odds_key="secret-odds-key")

    def refuse(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, None)
    monkeypatch.setattr(outside.urllib.request, "urlopen", refuse)
    assert "key was refused" in outside.fetch(con, "fb", *_span())
    html = client.post("/import/outside", data={"odds_key": "secret-odds-key"}).get_data(as_text=True)
    assert "key was refused" in html and "secret-odds-key" not in html and "ends -key" in html
    assert client.get("/quick").status_code == 200


def test_settings_save_test_and_remove_the_key(client, con, monkeypatch):
    a = Api([])
    monkeypatch.setattr(outside.urllib.request, "urlopen", a)
    html = client.post("/import/outside", data={"odds_key": "abcd1234"}).get_data(as_text=True)
    assert "The Odds API works: 2 leagues" in html and not a.paid                       # testing costs nothing
    client.post("/import/outside", data={"forget": "1"})
    assert not outside.active(con)


def test_the_page_says_what_the_outside_price_says(client, con, api):
    assert "No outside price" in client.get("/quick").get_data(as_text=True)
    outside.fetch(con, "fb", *_span())
    html = client.get("/quick?f=1&minp=60").get_data(as_text=True)
    assert "Pinnacle, the sharpest bookmaker," in html or "No outside price for this bet." in html
    assert outside.in_words({"gap": -4.2, "source": "Pinnacle"}) == "SportyBet pays 4% less than Pinnacle, the sharpest bookmaker, says is fair."
    assert "about what" in outside.in_words({"gap": -1.4, "source": "Pinnacle"}) and "more than" in outside.in_words({"gap": 2.0, "source": "Pinnacle"})
    assert [outside.rank(x) for x in ({"outside": {"gap": -1}}, {}, {"outside": {"gap": -5}})] == [0, 1, 2]
    html = client.get("/my-results?view=picks").get_data(as_text=True)
    assert "Where does SportyBet pay best?" in html and "Premier League" in html and "secret-odds-key" not in html


def test_without_a_key_nothing_is_asked_and_the_page_says_how(client, con, arsenal, monkeypatch):
    _put(con, future(arsenal, 30), 1)
    monkeypatch.setattr(outside.urllib.request, "urlopen", lambda *a, **k: 1 / 0)
    assert outside.fetch(con, "fb", *_span()) is None
    html = client.get("/quick").get_data(as_text=True)
    assert "the-odds-api.com" in html and "outside price for this bet" not in html


def test_a_fetch_brings_the_outside_price_before_the_ai_reads(client, con, arsenal, monkeypatch):
    ev = future(arsenal, 30)
    calendar(con, listed(ev, 1))
    a = Api([_event(at=ev["estimateStartTime"], h2h=(1.41, 5.0, 8.4))])
    monkeypatch.setattr(outside.urllib.request, "urlopen", a)
    seen = []
    monkeypatch.setattr(llm, "_call", lambda cfg, m, **k: seen.append(m[1]["content"]) or json.dumps({"games": [
        {"id": g["id"], "choice": 1, "reason": "Fair price.", "confidence": "medium"} for g in json.loads(m[1]["content"])["games"]]}))
    store.save_settings(con, odds_key="k", groq_key="k", groq_on=True)
    b = Button(client, con)
    r = client.post("/bridge/fetch-leagues", data={"sport": "fb", "tid": ["sr:tournament:17"], **_days(ev["estimateStartTime"])}, headers=HERE).get_json()
    b.click()
    b.send(r["id"], {"bizCode": 10000, "data": game(ev, 1)})
    said = b.done(r["id"])["summary"]
    client.get(f"/quick?from={_days(ev['estimateStartTime'])['from']}&to={_days(ev['estimateStartTime'])['to']}")
    assert "1 game compared with other bookmakers" in said and len(a.paid) == 1 and "outside_pays_pct" in seen[0]


def test_a_backed_bet_goes_before_one_that_only_looks_cheap():
    bet = lambda label, cost, prob, gap=None, type="result": {"label": label, "type": type, "cost": cost, "prob": prob, **({"outside": {"gap": gap, "source": "Pinnacle"}} if gap is not None else {})}
    out = ranking.one_of_each_type([bet("unknown", 0.5, .7), bet("backed", 1.5, .7, -1.5), bet("bad", 6.0, .7, -6.0, "goals"), bet("plain", 3.0, .7, None, "goals"), bet("corner", 2.0, .7, None, "corners")])
    assert [c["label"] for c in out] == ["backed", "corner", "plain"]


# ---- our own goal log ----

SEASON = {"queryUrl": "stats_season_fixtures/9", "doc": [{"event": "stats_season_fixtures", "data": {"matches": [
    {"_id": 1, "_sid": 1, "_seasonid": 9, "teams": {"home": {"uid": 42}, "away": {"uid": 34}}, "time": {"uts": 100}, "result": {"home": 2, "away": 1},
     "periods": {"p1": {"home": 0, "away": 0}, "ft": {"home": 2, "away": 1}}, "comment": "1:0 (55.) B.Saka, 1:1 (60.) W.Saliba (og), 2:1 (90.) K.Havertz (pen)"},
    {"_id": 2, "_sid": 1, "_seasonid": 9, "teams": {"home": {"uid": 42}, "away": {"uid": 7}}, "time": {"uts": 200}, "result": {"home": 0, "away": 0},
     "periods": {"p1": {"home": 0, "away": 0}}, "comment": None},
    {"_id": 3, "_sid": 1, "_seasonid": 9, "teams": {"home": {"uid": 7}, "away": {"uid": 42}}, "time": {"uts": 300}, "result": {}, "comment": ""}]}}]}


def test_the_season_file_gives_scores_and_scorers(con, arsenal):
    _put(con, future(arsenal, 30), 1)
    p = parser.parse_season_fixtures(SEASON)
    assert len(p["matches"]) == 2 and goal_log.save(con, p) == 1
    assert store.results(con) == {"sr:match:1": (0, 0, 2, 1)}                            # only games CodeMatch knows
    assert goal_log.recent(con, 42) == (2, {"b saka": 1, "k havertz": 1})                 # an own goal is nobody's form
    top = [{"name": "Saka, Bukayo", "goals": 9, "matches": 12, "penalties": 2}]
    assert goal_log.scorers(con, 42, top) == ["Saka, Bukayo: 9 goals in 12 games, 2 from penalties, scored in 1 of the last 2"]
    assert goal_log.about(con, 42, top, "Max Dowman") == "0 league goals this season, scored in 0 of the last 2 league games"
    assert goal_log.about(con, 99, [], "Somebody Else") is None
    assert goal_log.save(con, p) == 0 and con.execute("SELECT COUNT(*) FROM season_goals WHERE player<>''").fetchone()[0] == 3


def test_a_goal_belongs_to_the_team_whose_score_went_up():
    assert [g[0] for g in goal_log.goals("0:1 (3.) A.B, 1:1 (45+2.) C.D, 1:2 (80.) E.F (og)", 10, 20)] == [20, 10, 20]


def test_the_next_game_is_named_when_it_is_near(con, arsenal):
    ev = future(arsenal, 30)
    at = ev["estimateStartTime"]
    row = lambda i, home, ms, league: con.execute("INSERT INTO fixtures(event_id, sport_id, tournament_id, tournament, category, home, away, start_ms, n_total, simulated, seen_at) "
                                                  "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (f"sr:match:{i}", "sr:sport:1", "t", league, "x", home, "Other", ms, 1, 0, 1))
    row(5, "Arsenal", at + 3 * 86400000, "Champions League")
    row(6, "Leeds United", at + 8 * 86400000, "Premier League")
    assert goal_log.next_game(con, "Arsenal", at, "sr:sport:1") == {"in_days": 3, "competition": "Champions League"}
    assert goal_log.next_game(con, "Leeds United", at, "sr:sport:1") is None


# ---- corners and cards ----

CSV = "\ufeffDiv,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,HC,AC,HY,AY,HR,AR\nE0,{d},15:00,Arsenal,Leeds,2,1,2,4,1,4,0,0\nE0,{d},15:00,Chelsea,Leeds,2,1,9,9,9,9,1,0\n"


def test_corners_and_cards_are_filled_in_and_settled(con, arsenal, monkeypatch):
    from app.sources.sportybet import importer
    importer.import_text(con, json.dumps({"bizCode": 10000, "data": game(future(arsenal, 30), 1)}))
    played = int(time.time() * 1000) - 30 * 3600000
    con.execute("UPDATE events SET start_ms=?", (played,))
    con.commit()
    asked = []
    day = datetime.datetime.fromtimestamp(played / 1000, datetime.timezone.utc)
    monkeypatch.setattr(counts, "_download", lambda code, year: asked.append((code, year)) or CSV.replace("{d}", f"{day:%d/%m/%Y}"))
    assert counts.refresh(con) == 1 and asked[0][0] == "E0"
    assert tuple(con.execute("SELECT hc, ac, hy, ay, hr, ar FROM match_counts").fetchone()) == (2, 4, 1, 4, 0, 0)
    assert counts.refresh(con) == 0 and len(asked) == 1
    got = {d["name"]: d for d in record.by_type(con)}
    assert got["Corners"]["n"] == 1 and got["Cards"]["n"] == 1


def test_his_arsenal_leeds_corners_and_cards():
    n = {"hc": 2, "ac": 4, "hy": 1, "ay": 4, "hr": 0, "ar": 0}
    leg = lambda mid, spec, pick: {"match": "Arsenal v Leeds United", "market_id": mid, "specifier": spec, "pick": pick}
    assert counts.status(leg("900300", "total=4.5", "Over 4.5"), n) == "lost" and counts.status(leg("900301", "total=4.5", "Under 4.5"), n) == "won"
    assert counts.status(leg("900305", "total=2.5", "Under 2.5"), n) == "lost" and counts.status(leg("139", "total=4.5", "Over 4.5"), n) == "won"
    assert counts.status(leg("900302", "total=1.5", "Over 1.5"), n) is None                # first half only: these files do not say
    assert counts.status(leg("139", "total=4.5", "Over 4.5"), {**n, "hr": 1}) is None and counts.status(leg("139", "total=4.5", "Over 4.5"), None) is None


def test_the_season_name_of_a_file():
    at = lambda y, m: datetime.datetime(y, m, 10, tzinfo=datetime.timezone.utc).timestamp() * 1000
    assert [counts.season(at(2026, 12)), counts.season(at(2027, 5)), counts.season(at(2027, 8))] == ["2627", "2627", "2728"]
