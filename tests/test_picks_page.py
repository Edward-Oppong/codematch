"""Picks: one page. The filters are the law, and the supervisors swap in a better option only inside them."""
import json
import re

import pytest

from app import store
from app.analysis import choice, llm, today
from app.db import connect
from conftest import future, make_league, upload
from test_reasoning import _seed_sportradar_stats
from werkzeug.datastructures import MultiDict


@pytest.fixture
def con(client, app, arsenal):
    ev = future(arsenal, 5)
    upload(client, json.dumps(make_league([ev])))
    upload(client, json.dumps({"bizCode": 10000, "data": ev}))
    c = connect(app.config["DB_PATH"])
    _seed_sportradar_stats(c)
    return c


def _cands(con, sport="fb"):
    import time
    now = int(time.time() * 1000)
    [(_, c)] = today.games_with_candidates(con, sport, now, now + 3 * 86400000, families=choice.FAMILIES[sport])
    return c


def _f(sport="fb", **k):
    return choice.parse(MultiDict({"f": "1", **k}), None, sport)


def test_every_option_offered_is_inside_the_filters(con):
    cands = _cands(con)
    for mode in today.MODES:
        for k in ({}, {"zone": "low"}, {"zone": "medium"}, {"zone": "high"}, {"lo": "1.6", "hi": "1.9"}, {"minp": "60"}, {"dir": "no_unders"},
                  {"dir": "over"}, {"fam": "corners"}, {"fam": "btts"}, {"fam": "halves"}, {"fam": "winner", "lo": "1.3"}):
            f = _f(**k)
            opts = choice.options(cands, mode, f)
            assert opts, (mode, k)
            for c in opts:
                assert choice.fits(c, f), (mode, k, c["label"])


def test_the_market_filters_mean_what_they_say(con):
    names = lambda fam: {c["label"].split(":")[0] for c in _cands(con) if choice.fits(c, _f(fam=fam, lo="1.01", hi="100", minp="1"))}
    assert "1X2" in names("winner") and "Double Chance" in names("winner") and not any("&" in n or n.startswith(("1H", "2H")) for n in names("winner"))
    assert names("btts") and all("BTTS" in n for n in names("btts"))                        # the old page matched nothing here
    assert names("halves") and all(re.search("1H|2H|Half|Halves|HT", n) for n in names("halves"))   # nor here
    assert "Total" in names("goals") and not any("Corner" in n or "Booking" in n or "Handicap" in n for n in names("goals"))
    assert names("corners") and all("Corner" in n for n in names("corners"))
    assert names("bookings") and all("Booking" in n for n in names("bookings"))
    assert names("handicap") and all("Handicap" in n and "Corner" not in n for n in names("handicap"))


def _answer(pick):
    seen = []

    def call(cfg, messages, **k):
        data = json.loads(messages[1]["content"])
        seen.extend(data["games"])
        return json.dumps({"games": [{"id": g["id"], "choice": pick(g), "reason": "Better price for the chance.", "confidence": "medium"}
                                      for g in data["games"]]})
    return call, seen


def test_a_swap_is_applied_named_and_inside_the_filters(client, con, monkeypatch):
    store.save_settings(con, groq_key="k", groq_on=True, groq_research=False)
    call, seen = _answer(lambda g: 2)
    monkeypatch.setattr(llm, "_call", call)
    html = client.get("/quick?f=1&lo=1.5&hi=2.2&mode=value").get_data(as_text=True)
    offered = seen[0]["options"]
    assert len(offered) >= 2 and all(1.5 <= o["odds"] <= 2.2 for o in offered)
    assert "Swapped for a better option" in html and "(was " in html and "<b>1</b> swapped for better" in html
    odds = float(re.search(r'data-odds="([\d.]+)"', html).group(1))
    assert abs(odds - offered[1]["odds"]) < 0.01


def test_a_swap_to_a_worse_price_is_refused():
    g = {"options": [{"our_estimate": 0.70, "break_even": 0.66}, {"our_estimate": 0.80, "break_even": 0.83}, {"our_estimate": 0.62, "break_even": 0.59}]}
    v = lambda c: {"choice": c, "reason": "r", "confidence": "medium"}
    assert llm._trust_rules(v(1), g, "value")["choice"] == 0
    assert llm._trust_rules(v(2), g, "value")["choice"] == 2


def test_the_likeliest_set_reaches_the_total_odds(client, con, arsenal):
    for i, h in enumerate(("Home One", "Home Two")):
        ev = future(arsenal, 8 + i)
        ev.update(eventId=f"sr:match:77{i}", homeTeamName=h)
        upload(client, json.dumps({"bizCode": 10000, "data": ev}))
    store.save_settings(con, stats_first=False)
    html = client.get("/quick?f=1&goal=2&lo=1.3&hi=2").get_data(as_text=True)
    got = re.search(r"(\d) picks? ticked for total odds of (\d+\.\d+)", html)
    assert got and float(got.group(2)) >= 2
    ticked = [float(x) for x in re.findall(r"<input type=\"checkbox\" name=\"sel\" value='[^']*' checked\s+data-odds=\"([\d.]+)\"", html)]
    total = 1
    for o in ticked:
        total *= o
    assert len(ticked) == int(got.group(1)) and abs(total - float(got.group(2))) < 0.02
    assert "can't reach total odds of 900" in client.get("/quick?f=1&goal=900&lo=1.3&hi=2").get_data(as_text=True)


def test_filters_are_remembered_per_sport_and_can_be_cleared(client, con):
    client.get("/quick?f=1&zone=medium&dir=no_unders&days=7")
    html = client.get("/quick").get_data(as_text=True)
    assert 'value="medium" selected' in html and 'value="no_unders" selected' in html and 'value="7" selected' in html
    assert 'value="medium" selected' not in client.get("/quick?sport=bb").get_data(as_text=True)
    client.get("/quick?f=1&days=3")
    assert 'value="medium" selected' not in client.get("/quick").get_data(as_text=True)


def test_nonsense_filters_do_no_harm(client, con):
    r = client.get("/quick?f=1&lo=abc&hi=-4&minp=999&fam=zzz&zone=x&dir=y&goal=nan&days=99&tid=nope")
    assert r.status_code == 200
    assert client.get("/quick").status_code == 200


def test_nothing_in_the_filters_is_said_plainly(client, con):
    html = client.get("/quick?f=1&fam=corners&lo=90&hi=100&minp=90").get_data(as_text=True)
    assert "Nothing fits your filters" in html and "Clear filters" in html


def test_old_value_singles_links_keep_their_filters(client):
    r = client.get("/leagues/singles?fam=corners&mino=1.5&maxo=2.5&dir=no_unders")
    assert r.status_code == 302 and all(x in r.headers["Location"] for x in ("sport=fb", "fam=corners", "lo=1.5", "hi=2.5", "dir=no_unders"))
    assert "sport=bb" in client.get("/basketball/singles").headers["Location"]


def test_corner_picks_never_enter_the_track_record(client, con):
    html = client.get("/quick?f=1&fam=corners").get_data(as_text=True)
    assert '<article class="pick' in html
    assert con.execute("SELECT COUNT(*) FROM shown_picks").fetchone()[0] == 0         # a final score can't settle them


def test_the_background_review_answers_what_the_page_asks(app, client, con, monkeypatch):
    from app.routes import activity
    store.save_settings(con, groq_key="k", groq_on=True, groq_research=False, order="value")
    call, seen = _answer(lambda g: 1)
    monkeypatch.setattr(llm, "_call", call)
    client.get("/quick?f=1&zone=medium")
    store.save_settings(con, groq_model="m2")                # a new model, so nothing is answered yet
    seen.clear()
    import time
    now = int(time.time() * 1000)
    activity.warm(app.config["DB_PATH"], "fb", "value", now, now + 3 * 86400000)
    n = len(seen)
    html = client.get("/quick").get_data(as_text=True)
    assert n == 1 and len(seen) == 1 and "Groq agrees" in html        # the page used the saved answer


def test_the_page_groups_what_is_worth_a_stake(client, con):
    html = client.get("/quick").get_data(as_text=True)
    assert "Worth a stake (1)" in html and "Best on offer" not in html
    store.save_settings(con, stats_first=False)
    con.execute("DELETE FROM team_form_cache")
    con.execute("DELETE FROM league_standings")
    con.commit()
    html = client.get("/quick?mode=value").get_data(as_text=True)
    assert "Best on offer, no stake (1)" in html and "Worth a stake (" not in html


def test_total_odds_never_count_a_pick_that_can_give_the_stake_back(con):
    cands = _cands(con)
    f = _f(goal="3", lo="1.3", hi="2.2")
    assert any(c["push"] for c in cands)
    assert all(not c["push"] for c in choice.options(cands, "value", f))


def test_refused_prices_are_explained_not_hidden(client, con):
    store.save_settings(con, stats_first=False)
    con.execute("DELETE FROM team_form_cache")
    con.execute("DELETE FROM league_standings")
    con.commit()
    html = client.get("/quick?f=1&fam=corners&lo=2.1&hi=2.2&minp=40").get_data(as_text=True)
    assert "the safety check refused them all: even the cheapest costs about" in html and '<article class="pick' not in html


def test_today_is_gone_and_value_singles_is_the_page(client, con):
    """The only 'Today' left is a choice of day."""
    for url in ("/", "/quick", "/quick?sport=bb", "/games/", "/leagues/", "/basketball/", "/build", "/check", "/my-results", "/codes", "/import/"):
        html = client.get(url, follow_redirects=True).get_data(as_text=True)
        assert "</span> Value Singles</a>" in html and "</span> Today</a>" not in html and "<h1>Today" not in html, url
        assert "One pick per game</a>" not in html and "Every market</a>" not in html, url
    assert "<h1>Value Singles</h1>" in client.get("/quick").get_data(as_text=True)
