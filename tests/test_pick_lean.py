"""What each pick backs is read from the results it wins on, not from its name."""
import pytest

from app.analysis import basketball, markets, reasoning

FOOTBALL = [
    ("1", "", "Home", "home", None),
    ("1", "", "Draw", None, None),
    ("1", "", "Away", "away", None),
    ("10", "", "Home or Draw", "home", None),
    ("10", "", "Draw or Away", "away", None),
    ("10", "", "Home or Away", None, None),
    ("11", "", "Home", "home", None),
    ("12", "", "Away", "away", None),                  # Home No Bet: Away backs Away
    ("13", "", "Home", "home", None),
    ("60", "", "Home", "home", None),                  # first half
    ("83", "", "Away", "away", None),                  # second half
    ("16", "hcp=-1.5", "Home (-1.5)", "home", None),
    ("18", "total=2.5", "Over 2.5", None, "over"),
    ("18", "total=2.5", "Under 2.5", None, "under"),
    ("19", "total=0.5", "Under 0.5", "away", "under"),  # Home Total Under is against Home
    ("20", "total=1.5", "Over 1.5", "away", "over"),
    ("29", "", "Yes", None, "over"),
    ("29", "", "No", None, "under"),
    ("31", "", "No", "away", "over"),                   # Home Clean Sheet: No
    ("26", "", "Odd", None, None),
]


@pytest.mark.parametrize("mid,spec,desc,side,goals", FOOTBALL)
def test_football(mid, spec, desc, side, goals):
    leg = markets.leg_info(mid, spec, desc)
    assert reasoning.pick_lean(leg["label"], leg) == (side, goals)
    # picks loaded from the database have no masks
    stored = {"mid": mid, "spec": spec, "odesc": desc, "family": "goals"}
    assert reasoning.pick_lean(leg["label"], stored) == (side, goals)


BASKETBALL = [
    ("Winner", "Home", "home", None),
    ("Draw No Bet", "Away", "away", None),
    ("1H Winner", "Home", "home", None),
    ("Total", "Over 160.5", None, "over"),
    ("Home Total", "Under 80.5", "away", "under"),
    ("Away Total", "Over 80.5", "away", "over"),
    ("Handicap", "Away (+4.5)", "away", None),
]


@pytest.mark.parametrize("market,desc,side,goals", BASKETBALL)
def test_basketball(market, desc, side, goals):
    leg = basketball.leg_info("", "", desc, market_desc=market)
    assert reasoning.pick_lean(leg["label"], leg, is_bb=True) == (side, goals)


def test_form_counts_on_the_right_side():
    ctx = {"home": {"form_5": 1.3}, "away": {"form_5": 0.8}}

    def notes(mid, desc, spec=""):
        leg = markets.leg_info(mid, spec, desc)
        pros, cons, _ = reasoning._stat_alignment_notes(leg["label"], ctx, None, None, pick=leg)
        return pros, cons

    assert "Home recent form strong (1.30)" in notes("10", "Home or Draw")[0]
    assert "Home recent form strong (1.30)" in notes("11", "Home")[0]
    assert "Home recent form strong (1.30)" in notes("60", "Home")[0]
    for mid, desc, spec in (("12", "Away", ""), ("19", "Under 0.5", "total=0.5"), ("31", "No", "")):
        pros, cons = notes(mid, desc, spec)
        assert not pros and "Away recent form weak (0.80)" in cons
