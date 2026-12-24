"""Tests for Batch Code Surgeon and multi-code audit engine."""
import json
import pytest
from conftest import future, make_league, upload


def test_batch_surgeon_page_loads(client):
    res = client.get("/codes/batch-surgeon")
    assert res.status_code == 200
    page = res.get_data(as_text=True)
    assert "Batch Code Surgeon" in page
    assert "Codes Audited" in page
    assert "Toxic Legs Cured" in page


def test_batch_surgeon_with_codes(client, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))

    # Fetch codehub or create code
    code_text = open("tests/fixtures/codehub.json", encoding="utf-8").read()
    upload(client, code_text, "codehub.json")

    res = client.get("/codes/batch-surgeon")
    assert res.status_code == 200
    page = res.get_data(as_text=True)
    assert "Batch Code Surgeon" in page
    assert "Toxicity" in page
    assert "Grade" in page


def test_batch_surgeon_single_code(client, arsenal):
    ev = future(arsenal)
    upload(client, json.dumps(make_league([ev])))
    code_text = open("tests/fixtures/codehub.json", encoding="utf-8").read()
    upload(client, code_text, "codehub.json")

    res = client.get("/codes/batch-surgeon?code=D7YYMC")
    assert res.status_code == 200
    page = res.get_data(as_text=True)
    assert "D7YYMC" in page


def test_surgeon_upgrades_grade_f_to_grade_b_and_a(client, arsenal):
    """A Grade F high-drag code must be upgraded to Grade B (default) or Grade A by Batch Surgeon & Review."""
    from app.analysis import codes as review
    from test_fixtures_across_codes import multi_code

    games = []
    for i in range(12):
        g = future(arsenal, hours=5 + i)
        g["eventId"], g["homeTeamName"], g["awayTeamName"] = f"sr:match:{800 + i}", f"TeamH{i}", f"TeamA{i}"
        upload(client, json.dumps({"bizCode": 10000, "data": g}))
        games.append(g)

    # 12 high-margin legs (Correct Score / Exact / Under / high-drag picks -> Grade F)
    legs = [(g, "18", "total=2.5", "Over 2.5") for g in games]
    # Force an explicitly toxic 12-leg Grade F code via code payload
    code_obj = multi_code("GRADF1", legs)
    for out in code_obj["data"]["outcomes"]:
        for m in out["markets"]:
            for o in m["outcomes"]:
                o["odds"] = "1.80"
                o["probability"] = "0.48"   # ret = 0.864 -> 0.864^12 = 0.173 -> Grade F!
    upload(client, json.dumps(code_obj))

    # 1. Batch Surgeon defaults to target Grade B -> upgrades Grade F -> Grade B (or A)
    res_b = client.get("/codes/batch-surgeon?code=GRADF1")
    assert res_b.status_code == 200
    html_b = res_b.get_data(as_text=True)
    assert "Grade F" in html_b
    assert ("Cured: <span class=\"pill good\">Grade B</span>" in html_b
            or "Cured: <span class=\"pill good\">Grade A</span>" in html_b)

    # 2. Code review 1-click cure to Grade A
    res_a = client.get("/code/GRADF1?cure=A")
    assert res_a.status_code == 200
    html_a = res_a.get_data(as_text=True)
    assert "Grade F → Grade A" in html_a
