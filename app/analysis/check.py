"""Check results: how a booking code or a match ended. Codes and matches CodeMatch already knows are read from what it saved, so an old code can be checked
even when SportyBet no longer opens it."""
import json
import math
import re
import time
from urllib.parse import unquote

from .. import store
from . import counts, record, settle, words

MOST = 50
DECIDED = ("won", "lost", "void")


def read(text):
    """(codes, match ids, what could not be read) from what the person pasted: booking codes, match numbers or links of match pages."""
    codes, matches, bad = [], [], []
    for t in re.split(r"[\s,;]+", unquote(text or "")):
        if not t:
            continue
        m = re.search(r"sr:match:(\d{1,12})", t) or re.fullmatch(r"(\d{7,12})", t)
        if m:
            matches.append(f"sr:match:{m.group(1)}")
        elif re.fullmatch(r"[A-Za-z0-9]{4,12}", t):
            codes.append(t.upper())
        else:
            bad.append(t[:40])
    return list(dict.fromkeys(codes)), list(dict.fromkeys(matches)), bad


def made(con, days=14):
    """The codes made with CodeMatch lately, the newest first."""
    return [r["key"].split(":", 1)[1] for r in con.execute("SELECT key FROM blobs WHERE key LIKE 'made_code:%' AND saved_at>? ORDER BY saved_at DESC LIMIT ?",
                                                          (int(time.time()) - days * 86400, MOST))]


def legs_of(con, code):
    """The picks of a code: as fetched from SportyBet, else as CodeMatch wrote them down when it made the code."""
    legs = store.load_legs(con, code)
    if legs:
        return legs
    kept = store.get_blob(con, f"made_code:{code}")
    out = []
    for p in (kept[0].get("picks") if kept else None) or []:
        s = p.get("sel") or {}
        if not s.get("eventId"):
            continue
        ev = con.execute("SELECT sport_id, start_ms FROM events WHERE event_id=?", (s["eventId"],)).fetchone()
        market, _, pick = (p.get("label") or "").partition(": ")
        out.append({"code": code, "event_id": s["eventId"], "match": p.get("match") or "", "market": market, "pick": pick, "odds": p.get("odds") or 0, "prob": p.get("prob"),
                    "market_id": str(s.get("marketId") or ""), "specifier": s.get("specifier") or "", "outcome_id": s.get("outcomeId"),
                    "sel_key": f'{s["eventId"]}|{s.get("marketId")}|{s.get("specifier") or ""}|{s.get("outcomeId")}',
                    "start_ms": ev["start_ms"] if ev else None, "sport_id": ev["sport_id"] if ev else None})
    return out


def _start(con, event_id):
    for table in ("events", "fixtures", "shown_picks"):
        r = con.execute(f"SELECT home, away, start_ms FROM {table} WHERE event_id=?", (event_id,)).fetchone()
        if r:
            return f'{r["home"]} v {r["away"]}', r["start_ms"]
    kept = store.get_blob(con, f"match_name:{event_id}")
    return (kept[0]["match"], kept[0].get("start_ms")) if kept else (None, None)


def need(con, codes, matches, now_ms, live=False):
    """[(match id, name)] of the games to ask SportyBet about: over by the clock, and no score saved. A match given by its number is asked for even when its
    kick-off is not known. live: games that are being played too, for the score of now."""
    have, out = {r[0] for r in con.execute("SELECT event_id FROM results")}, {}
    said = store.manual_results(con)                                # he said himself how it ended
    over = lambda start: (start or 0) + (0 if live else settle.AFTER_KICKOFF_MS) < now_ms
    for c in codes:
        for l in legs_of(con, c):
            if (c, l["sel_key"]) not in said and l["event_id"] not in have and over(l["start_ms"]):
                out[l["event_id"]] = l["match"]
    for e in matches:
        name, start = _start(con, e)
        if e not in have and (start is None or over(start)):
            out[e] = name or f"match {e.split(':')[-1]}"
    return list(out.items())


def _score(s):
    return f"{s[0] + s[2]}:{s[1] + s[3]}" if s else None


def code(con, name, now_ms, saved=None):
    """How one code ended, or None when its picks are not known."""
    legs = legs_of(con, name)
    if not legs:
        return None
    results, manual, periods, counted = saved or load(con)
    rows = []
    for l in legs:
        s, mark = results.get(l["event_id"]), manual.get((name, l["sel_key"]))
        status = settle.leg_status(l, s, mark, periods.get(l["event_id"]))
        if status == "manual":
            status = counts.status(l, counted.get(l["event_id"])) or "manual"
        start = l.get("start_ms") or 0
        if status in ("pending", "manual") and s is None:
            status = "coming" if start > now_ms else "playing" if start and start + settle.AFTER_KICKOFF_MS >= now_ms else "pending"
        live = store.get_blob(con, f'live:{l["event_id"]}') if status == "playing" else None
        live = live[0] if live and time.time() - live[1] < 3 * 3600 else None
        if live:                                                 # as if the game ended now: a picture, not a result
            as_now = settle.leg_status(l, tuple(live["res"]))
            live = {**live, "word": {"won": "winning now", "lost": "losing now"}.get(as_now)}
        home, _, away = (l["match"] or "").partition(" v ")
        rows.append({**l, "status": status, "score": _score(s), "marked": bool(mark), "live": live,
                     "say": words.say(f'{l["market"]}: {l["pick"]}', home, away, {"mid": l["market_id"], "spec": l["specifier"], "odesc": l["pick"]}, l.get("sport_id") == "sr:sport:2")})
    n = {k: sum(r["status"] == k for r in rows) for k in ("won", "lost", "void", "manual", "pending", "playing", "coming")}
    status = "lost" if n["lost"] else "won" if n["won"] + n["void"] == len(rows) else "open"
    pays = math.prod(r["odds"] for r in rows if r["status"] == "won") if status == "won" else None
    order = {"lost": 0, "manual": 1, "pending": 2, "playing": 3, "coming": 4, "void": 5, "won": 6}
    rows.sort(key=lambda r: (order[r["status"]], r.get("start_ms") or 0))
    return {"code": name, "rows": rows, "n": n, "total": len(rows), "status": status, "back": 100 * pays if pays is not None else 0 if status == "lost" else None,
            "odds": math.prod(r["odds"] or 1 for r in rows)}


def mark(con, name, sel_key, status):
    """He says how a pick of a code ended. The same pick in his other codes ended the same way, so it is said once. An empty status takes it back."""
    same = {name} | {r["code"] for r in con.execute("SELECT code FROM selections WHERE sel_key=?", (sel_key,))}
    same |= {r["code"] for r in con.execute("SELECT code FROM my_codes") if any(l["sel_key"] == sel_key for l in legs_of(con, r["code"]))}
    for c in same:
        store.set_leg_result(con, c, sel_key, status if status in DECIDED else None)


def mine(con, now_ms):
    """His codes, the newest first: [{code, used, result or None when its picks are not known}]."""
    saved = load(con)
    return [{"code": r["code"], "used": bool(r["used"]), "at": r["added_at"], "r": code(con, r["code"], now_ms, saved)}
            for r in con.execute("SELECT * FROM my_codes ORDER BY added_at DESC, rowid DESC LIMIT ?", (MOST,))]


def match(con, event_id, saved=None):
    """The score of a match, and how the picks CodeMatch showed for it ended."""
    name, start = _start(con, event_id)
    s = (saved or load(con))[0].get(event_id)
    if not event_id.replace("sr:match:", "").isdigit():
        return None
    shown = [{"status": st, "odds": r["odds"], "say": words.say(r["label"], r["home"], r["away"], dict(r), r["sport"] == "bb")}
             for r, st in record.outcomes(con, f"WHERE event_id='{event_id}'")]
    return {"id": event_id.split(":")[-1], "match": name or f"Match {event_id.split(':')[-1]}", "start_ms": start, "score": _score(s), "half": f"{s[0]}:{s[1]}" if s else None, "picks": shown}


def load(con):
    return (store.results(con), store.manual_results(con), store.result_periods(con), {r["event_id"]: dict(r) for r in con.execute("SELECT * FROM match_counts")})
