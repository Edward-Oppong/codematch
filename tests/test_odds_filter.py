"""Odds as a range or as one number, and bets that win 9 and 10 times in 10 (Eddie, 30 Dec 2026)."""
import json
import re

import pytest

from app import store
from app.analysis import bet_types, choice
from app.db import connect
from conftest import future
from test_bet_types import _put
from werkzeug.datastructures import MultiDict

pytestmark = pytest.mark.strong


@pytest.fixture
def con(app, arsenal):
    c = connect(app.config["DB_PATH"])
    for i in range(1, 4):
        _put(c, {**future(arsenal, 30), "homeTeamName": f"Alpha{i}", "awayTeamName": f"Beta{i}"}, i)
    return c


def _page(client, **f):
    html = client.get("/quick", query_string={"f": 1, **f}).get_data(as_text=True)
    return html, [float(x) for x in re.findall(r'name="sel"[^>]*data-odds="([\d.]+)"', html)], [float(x) for x in re.findall(r'name="sel"[^>]*data-prob="([\d.]+)"', html)]


def test_nine_and_ten_times_in_ten_bring_picks(client, con):
    for w, low in ((90, 1.05), (95, 1.02)):
        html, odds, probs = _page(client, lo=1.2, hi=10, minp=w)
        assert len(odds) == 3 and all(p >= w / 100 for p in probs) and all(low <= o < 1.12 for o in odds)
        assert f'<option value="{w}" selected>' in html and f"so the odds start from {low:g}" in html and "no bet wins every time" in html
    assert "9 times in 10" in html and "10 times in 10 (95% or more)" in html


def test_the_choice_is_not_kept_and_eight_still_starts_where_he_said(client, con):
    _page(client, lo=1.2, hi=10, minp=90)
    f = choice.parse(MultiDict(), choice.saved(store.settings(con), "fb"), "fb")
    assert (f["minp"], f["lo"], f["own"]) == (80.0, 1.10, False)
    assert min(_page(client, lo=1.01, hi=10, minp=90)[1]) < 1.05                               # typed by hand: his number counts
    html, odds, _ = _page(client, lo=1.2, hi=10, minp=80)
    assert all(o >= 1.2 for o in odds) and "odds-note" not in html


def test_one_number(client, con):
    html, odds, _ = _page(client, how="one", at="1.5", lo=1.2, hi=10, minp=50)
    assert len(odds) == 3 and all(1.47 <= o <= 1.53 for o in odds) and 'name="at" value="1.5"' in html and "count as 1.5" in html
    assert "Using your choice: odds of about 1.5" in html
    again = client.get("/quick").get_data(as_text=True)                                         # not remembered: an old choice must not narrow the next list
    assert 'name="at" value=""' in again and "Using your choice" not in again
    html, odds, _ = _page(client, how="range", at="1.5", lo=1.2, hi=10, minp=50)
    assert 'name="at" value=""' in html and "count as" not in html
    assert _page(client, how="one", at="", lo=1.3, hi=2, minp=50)[1]                            # left empty: the range counts
    assert choice.around(1.01)[0] == 1.01


def test_one_number_that_can_not_win_that_often_says_so(client, con):
    html, odds, _ = _page(client, how="one", at="1.5", minp=90)
    assert odds and "none is at 1.5" in html and "50" not in re.search(r'id="odds-note">([^<]*)', html).group(1).split("at least")[1]


def test_games_of_an_older_version_get_these_bets_once(app, con):
    con.execute("DELETE FROM type_bets WHERE odds<1.15")
    con.commit()
    low = lambda: con.execute("SELECT COUNT(DISTINCT event_id) FROM type_bets WHERE odds<1.1").fetchone()[0]
    assert low() == 0 and bet_types.refill(app.config["DB_PATH"]) == 3 and low() == 3 and bet_types.refill(app.config["DB_PATH"]) == 0


def test_the_parlay_builder_has_them_too(client, con):
    html = client.get("/build?odds=1.12&minp=90").get_data(as_text=True)
    probs = [float(p) for p in re.findall(r'data-prob="([\d.]+)"', html)]
    assert probs and all(p >= .9 for p in probs)
