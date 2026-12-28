"""A data folder saved by an older version opens in this one: tables that came later are added, and what was saved stays."""
import json
import sqlite3

import pytest

from app import create_app
from app.db import connect
from conftest import future, make_league, upload

LATER = ("market_rules", "season_strength", "market_kinds")


@pytest.mark.strong
def test_a_database_without_the_newer_tables_opens_and_works(tmp_path, arsenal):
    path = str(tmp_path / "old.db")
    first = create_app({"DB_PATH": path, "TESTING": True}).test_client()
    ev = future(arsenal, 5)
    upload(first, json.dumps(make_league([ev])))
    upload(first, json.dumps({"bizCode": 10000, "data": ev}))
    raw = sqlite3.connect(path)
    for t in LATER:
        raw.execute(f"DROP TABLE {t}")
    raw.commit()
    raw.close()
    c = create_app({"DB_PATH": path, "TESTING": True}).test_client()
    for url in ("/quick", "/quick?sport=bb", "/markets", "/my-results", "/import/"):
        assert c.get(url).status_code == 200, url
    con = connect(path)
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    assert set(LATER) <= have and "market_kinds_ev" in have
    assert con.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_every_table_is_the_same_in_an_old_and_a_new_database(tmp_path):
    new = connect(str(tmp_path / "new.db"))
    names = lambda c: {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    old = sqlite3.connect(str(tmp_path / "old.db"))
    old.execute(new.execute("SELECT sql FROM sqlite_master WHERE name='events'").fetchone()[0])
    old.commit()
    old.close()
    missing = names(new) - names(connect(str(tmp_path / "old.db")))
    assert not {m for m in missing if new.execute("SELECT tbl_name FROM sqlite_master WHERE name=?", (m,)).fetchone()[0] != "events"}
