"""The games the person wants looked at: after the price check, before the stats.

fair:<match>  the cheapest option of a game that passed the price check
pick:<match>  {"no": bool, "nostats": bool}: chosen, or left unticked. nostats: chosen though Sportradar has nothing on it.
Only a chosen game gets stats, goes to the supervisors and can give a pick on Value Singles.
"""
import time

from . import store

FRESH_HOURS = 12
KEEP_DAYS = 14


def _mid(event_id):
    return str(event_id).split(":")[-1]


def all_marks(con):
    """{match number: mark} of every game that was ticked or left unticked."""
    import json
    return {r["key"].split(":")[-1]: json.loads(r["body"]) for r in con.execute("SELECT key, body FROM blobs WHERE key LIKE 'pick:%'")}


def set_fair(con, event_id, best):
    store.put_blob(con, f"fair:{_mid(event_id)}", "meta", {**best, "ts": int(time.time())})


def mark(con, event_id, on=True, nostats=False):
    store.put_blob(con, f"pick:{_mid(event_id)}", "meta", {"no": not on, "nostats": bool(on and nostats), "ts": int(time.time())})


def tidy(con):
    con.execute("DELETE FROM blobs WHERE (key LIKE 'pick:%' OR key LIKE 'fair:%') AND saved_at<?", (int(time.time()) - KEEP_DAYS * 86400,))
    con.commit()


def stats_word(con, event_id):
    """'Available', 'None' or 'Not checked': what Sportradar says it has for this game."""
    mid = _mid(event_id)
    if store.get_blob(con, f"sr_none:{mid}"):
        return "None"
    known = store.get_blob(con, f"sr_match:{mid}")
    if not known:
        return "Not checked"
    covers = known[0].get("covers") or {}
    return "None" if covers and not any(covers.values()) else "Available"


def listing(con, sport_id, now_ms):
    """The games that passed the price check and have not started, cheapest first, with what the person needs to choose."""
    from .analysis import price, words
    bb, out, marks, blocked = sport_id == "sr:sport:2", [], all_marks(con), store.banned_ids(con)
    for r in con.execute("SELECT event_id, home, away, category, tournament, start_ms, full_at FROM events WHERE COALESCE(sport_id, 'sr:sport:1')=? "
                         "AND start_ms>? AND full_at>?", (sport_id, now_ms + 600_000, int(time.time()) - FRESH_HOURS * 3600)).fetchall():
        fair = store.get_blob(con, f"fair:{_mid(r['event_id'])}")
        if not fair or r["event_id"] in blocked:
            continue
        b, m, stats = fair[0], marks.get(_mid(r["event_id"])), stats_word(con, r["event_id"])
        out.append({"eid": r["event_id"], "name": f"{r['home']} v {r['away']}", "start_ms": r["start_ms"], "stats": stats,
                    "league": ", ".join(x for x in (r["category"], r["tournament"]) if x), "odds": b["odds"], "prob": b["prob"], "cost": b["cost"],
                    "say": words.say(b["label"], r["home"], r["away"], b, bb), "system": b["cost"] <= price.SYSTEM_LIMIT, "decided": bool(m),
                    "tick": not m["no"] if m else b["cost"] <= price.SYSTEM_LIMIT and stats != "None"})
    return sorted(out, key=lambda g: (not g["system"], g["cost"]))
