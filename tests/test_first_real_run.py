"""What the first real run showed: one sided stats, a wrong margin on stake back bets, and too few picks left."""
import pytest

from app import store
from app.analysis import edge, reasoning, supervisor, today
from app.db import connect
from conftest import future
from test_reasoning import _seed_sportradar_stats
from test_worth_a_stake import _c


def test_a_stake_back_bet_shows_its_real_margin_and_break_even():
    """Ipswich v Brentford, under 4 with the stake back on exactly 4, at 1.33: the card said 19% margin and 75.2%."""
    e = edge.numbers(_c(odds=1.33, prob=0.609, adjusted=0.631, push=0.179, kelly=0.0))
    assert abs(e["margin"] - 0.011) < 0.001 and abs(e["break_even"] - 0.617) < 0.001 and abs(e["ev"] - 0.018) < 0.001
    o = supervisor.option("Total: Under 4", "A", "B", False, 1.33, 0.609, 0.179)
    assert o["break_even"] == 0.617 and o["stake_back_chance"] == 0.179


def _side(**k):
    return {"found": True, "n_recent": 8, "avg_gf": 2.4, "avg_ga": 0.6, "form_5": 1.2, **k}


@pytest.mark.parametrize("bb", [False, True])
def test_stats_for_one_team_count_as_no_stats(bb):
    fit = (lambda c: reasoning._stats_basketball_fit(c, None)) if bb else reasoning._stats_football_fit
    for ctx in ({"home": _side(), "away": {}}, {"home": {}, "away": _side()}):
        assert fit(ctx) == (None, 0.0) and not reasoning.both_teams_known(ctx, bb)
    both = {"home": _side(), "away": _side()}
    assert fit(both)[0] and fit(both)[1] >= 0.15 and reasoning.both_teams_known(both, bb)


def test_one_team_corners_count_as_no_stats():
    one = reasoning._stats_count_market_fit({"home": {"season_stats": {"corner_kicks_avg": 9.0}}, "away": {}}, [], "corners")
    assert one["stat"] is None and one["evidence"] == 0
    two = reasoning._stats_count_market_fit({"home": {"season_stats": {"corner_kicks_avg": 6.0}}, "away": {"season_stats": {"corner_kicks_avg": 5.0}}}, [], "corners")
    assert two["stat"] and two["evidence"] >= 0.9


@pytest.mark.stats_required
def test_a_game_with_one_team_known_waits_and_both_counts_agree(client, app, arsenal):
    con = connect(app.config["DB_PATH"])
    store.save_event(con, future(arsenal, 5))
    _seed_sportradar_stats(con)
    for t in ("team_form_cache", "league_standings"):
        con.execute(f"DELETE FROM {t} WHERE team_name='Leeds United'")
    con.commit()
    html = client.get("/quick?mode=value&days=3").get_data(as_text=True)
    assert "Waiting for stats: 1 game" in html and '<article class="pick' not in html
    _seed_sportradar_stats(con)
    html = client.get("/quick?mode=value&days=3").get_data(as_text=True)
    assert "Stats in for 1 of 1" in html and '<article class="pick' in html and "from 1 game with stats" in html


def test_the_league_table_of_both_teams_is_enough_but_form_can_be_added(client, app, arsenal):
    con = connect(app.config["DB_PATH"])
    store.save_event(con, future(arsenal, 5))
    _seed_sportradar_stats(con)
    con.execute("DELETE FROM team_form_cache")
    con.commit()
    html = client.get("/quick?step=2").get_data(as_text=True)
    assert "Stats in for 1 of 1" in html and "judged on the league table only" in html


