"""Tests for CodeMatch 3.0 Phase 1 — Historical Data Foundation & Leak-Free Feature Store."""
import pytest

from app import db
from app.analysis import features
from app.sources.football_data import importer


SAMPLE_CSV = """\ufeffDiv,Date,HomeTeam,AwayTeam,FTHG,FTAG,HTHG,HTAG,HS,AS,HST,AST,HC,AC,B365H,B365D,B365A,B365>2.5,B365<2.5,PSCH,PSCD,PSCA
E0,16/08/2024,Man United,Fulham,1,0,0,0,14,10,5,2,7,8,1.60,4.20,5.25,1.65,2.20,1.58,4.35,5.60
E0,24/08/24,Arsenal,Man United,2,0,1,0,16,8,6,3,9,4,1.45,4.50,7.00,1.72,2.10,1.42,4.75,7.50
E0,01/09/2024,Man United,Liverpool,0,3,0,2,8,11,3,3,5,2,3.80,3.90,1.85,1.55,2.40,3.95,3.90,1.88
E0,14/09/2024,Southampton,Man United,0,3,0,2,6,20,2,10,3,10,4.50,3.80,1.75,1.70,2.15,4.60,3.85,1.78
"""


def test_schema_and_csv_import(tmp_path):
    con = db.connect(str(tmp_path / "test.db"))
    n = importer.import_csv_text(con, SAMPLE_CSV, "E0", "2425")
    assert n == 4

    # Idempotent re-import updates without duplicating
    n2 = importer.import_csv_text(con, SAMPLE_CSV, "E0", "2425")
    assert n2 == 4
    count = con.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0]
    assert count == 4

    # Verify both dd/mm/yyyy and dd/mm/yy dates + Pinnacle closing odds parsed
    row = con.execute(
        "SELECT * FROM historical_matches WHERE home_team='Arsenal' AND away_team='Man United'"
    ).fetchone()
    assert row["match_date"] == "2024-08-24"
    assert row["fthg"] == 2 and row["ftag"] == 0
    assert row["close_h"] == pytest.approx(1.42)
    assert row["odds_o25"] == pytest.approx(1.72)


def test_team_aliases_and_normalization(tmp_path):
    con = db.connect(str(tmp_path / "test.db"))
    features.add_team_alias(con, "Manchester United", "Man United")
    assert features.normalize_team("Manchester United", con) == "Man United"
    assert features.normalize_team("Arsenal FC", con) == "Arsenal"


def test_chronological_features_are_leak_free(tmp_path):
    con = db.connect(str(tmp_path / "test.db"))
    importer.import_csv_text(con, SAMPLE_CSV, "E0", "2425")

    # Before first match: no prior matches exist -> played == 0
    f0 = features.team_form(con, "Man United", before_date="2024-08-16")
    assert f0["played"] == 0
    assert f0["gf_avg"] is None

    # Before 2024-09-01 (Liverpool match): only the 2 August matches count!
    # 16/08: Man United 1-0 Fulham (3 pts, gf=1, ga=0, hs=14)
    # 24/08: Arsenal 2-0 Man United (0 pts, gf=0, ga=2, as=8)
    # Future matches (01/09 and 14/09) MUST NOT leak in.
    f_sep1 = features.team_form(con, "Man United", before_date="2024-09-01")
    assert f_sep1["played"] == 2
    assert f_sep1["gf_avg"] == pytest.approx(0.5)
    assert f_sep1["ga_avg"] == pytest.approx(1.0)
    assert f_sep1["pts_avg"] == pytest.approx(1.5)
    assert f_sep1["shots_avg"] == pytest.approx(11.0)
    assert f_sep1["rest_days"] == 8  # 2024-09-01 minus 2024-08-24

    # Home-only venue split before 2024-09-01: only 16/08 Fulham match
    f_home = features.team_form(con, "Man United", before_date="2024-09-01", venue="home")
    assert f_home["played"] == 1
    assert f_home["gf_avg"] == pytest.approx(1.0)

    # Full match_features bundle
    mf = features.match_features(con, "E0", "Man United", "Liverpool", "2024-09-01")
    assert mf["baseline"]["n"] == 2
    assert mf["home_all"]["played"] == 2
    assert mf["away_all"]["played"] == 0
