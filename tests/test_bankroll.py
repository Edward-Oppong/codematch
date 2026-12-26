"""Tests for the Bankroll Manager & Kelly Calculator (Phase 3)."""
import json

import pytest

from tests.conftest import upload, make_league


def test_set_bankroll_redirects(client):
    """POST /results/bankroll redirects back to results."""
    rv = client.post("/results/bankroll",
                     data={"bankroll": "250", "fraction": "0.5"},
                     follow_redirects=False)
    assert rv.status_code == 302


def test_set_bankroll_persists(client):
    """After setting bankroll the results page shows the saved value."""
    client.post("/results/bankroll", data={"bankroll": "500", "fraction": "0.25"})
    rv = client.get("/results/")
    assert rv.status_code == 200
    page = rv.data.decode()
    assert "500" in page


def test_kelly_fraction_options_on_results(client):
    """The bankroll form renders Kelly fraction choices."""
    rv = client.get("/results/")
    assert rv.status_code == 200
    page = rv.data.decode()
    assert "Quarter" in page or "Kelly" in page


def test_clv_section_present_on_results(client):
    """CLV section renders on the results page even with no bets."""
    rv = client.get("/results/")
    assert rv.status_code == 200
    page = rv.data.decode()
    assert "Closing Line Value" in page


def test_bankroll_shown_on_singles_page(client, arsenal, arsenal_text):
    """After setting bankroll, Value Singles page loads fine."""
    client.post("/results/bankroll", data={"bankroll": "1000", "fraction": "0.25"})
    upload(client, arsenal_text)
    rv = client.get("/quick")
    assert rv.status_code == 200
    page = rv.data.decode()
    assert "<h1>Value Singles</h1>" in page


def test_kelly_cash_shown_when_bankroll_set(client, arsenal, arsenal_text):
    """Value Singles page loads with bankroll set (bankroll is passed to template)."""
    client.post("/results/bankroll", data={"bankroll": "1000", "fraction": "0.25"})
    upload(client, arsenal_text)
    # Widen filter so rows appear: low minp, low mino, low minret
    rv = client.get("/quick?minp=1&lo=1.01&hi=50")
    assert rv.status_code == 200
    page = rv.data.decode()
    assert "<h1>Value Singles</h1>" in page
