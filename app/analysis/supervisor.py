"""The supervisor: Groq decides last, on every output, before the person sees or uses it.

Every page that shows picks, and every route that turns picks into a booking code, sends its picks through here.
Groq keeps a pick, swaps it for the other option on offer, or leaves it out. It only chooses among options the program
already priced and checked. If Groq is off, has no key, or fails, the pick is shown as "Not reviewed", never as approved.
"""
from .. import store
from . import dossier, llm, words

MAX_UNITS = 16          # most games Groq reviews in one page load, which keeps a load inside Groq's free rate limit


def active(con):
    return llm.active(con)


def option(label, home, away, bb, odds, prob, push=0.0):
    """One option for Groq, in plain words and plain numbers."""
    out = {"say": words.plain_pick(label, home, away, bb), "label": label, "odds": round(float(odds), 2)}
    if prob:
        out["bookmaker_chance"] = round(float(prob), 3)
    if odds:
        out["break_even"] = round((1.0 - float(push or 0)) / float(odds), 3)
    if push:
        out["stake_back_chance"] = round(float(push), 3)
    return out


def unit(con, uid, ev, options, cache=None):
    """One game's facts: who plays, the stats sheet (or 'no stats'), and the options to choose between."""
    cache = cache if cache is not None else {}
    bb = str(ev.get("sport_id") or "") == "sr:sport:2"
    eid = ev.get("event_id") or str(uid).split("#")[0]
    if eid not in cache:
        cache[eid] = dossier.build(con, ev.get("home") or "", ev.get("away") or "", "sr:sport:2" if bb else "sr:sport:1", eid)
    return {"id": str(uid), "match": f'{ev.get("home")} v {ev.get("away")}', "tournament": ev.get("tournament"),
            "kickoff": ev.get("start_ms"), "basis": "prices and stats" if cache[eid].get("found") else "prices only",
            "stats": cache[eid], "options": options}


def run(con, units, mode, task="pick", max_units=MAX_UNITS, cached_only=False):
    """({unit id: verdict}, page note or None, state). state is 'off', 'reviewed' or 'error'."""
    if not units:
        return {}, None, "reviewed" if active(con) else "off"
    if not active(con):
        return {}, None, "off"
    units = units[:max_units]
    need = [u for u in units if not (u.get("stats") or {}).get("found")]
    notes, web_note = llm.research(con, need, cached_only=cached_only) if need else ({}, None)
    for u in units:
        if notes.get(u["id"]):
            u["web_notes"] = notes[u["id"]]
    verdicts, note = llm.judge(con, units, mode, task)
    state = "error" if (note and not verdicts) else "reviewed"
    return verdicts, note or web_note, state


def _event(con, eid):
    got = store.get_event(con, eid)
    return {**got[0], "event_id": eid} if got else None


def vet_selections(con, sels, mode):
    """The last check before a booking code is made. Returns (kept selections, notes [{why}], state).
    A pick Groq flags is taken out and named in the notes. If Groq could not review, nothing is removed and the notes say so."""
    if not sels or not active(con):
        return sels, [], "off"
    picks = store.find_picks(con, sels)
    units, cache = [], {}
    for i, (s, p) in enumerate(zip(sels, picks)):
        ev = _event(con, s["eventId"])
        if not ev or not p:
            continue
        bb = str(ev.get("sport_id") or "") == "sr:sport:2"
        units.append(unit(con, f"{s['eventId']}#{i}", ev, [option(p["label"], ev.get("home"), ev.get("away"), bb, p["odds"], p["prob"], p.get("push_prob"))], cache))
    verdicts, note, state = run(con, units, mode, task="slip", max_units=80, cached_only=True)
    strict = llm.config(con)["strict"]
    if state == "error":
        if strict:
            return [], [{"why": f"Groq could not review these picks ({note or 'no answer'}), so no code was made. "
                                "Try again, or turn off strict review in Settings."}], state
        return sels, [{"why": f"Groq could not review these picks ({note or 'no answer'}), so they were not reviewed."}], state
    drop, notes = set(), []
    for u in units:
        i = int(u["id"].rsplit("#", 1)[1])
        v = verdicts.get(u["id"])
        if v and v["choice"] is None:
            drop.add(i)
            notes.append({"why": f'{u["match"]}: left out by Groq. {v["reason"]}'})
        elif not v:
            if strict:
                drop.add(i)
                notes.append({"why": f'{u["match"]}: left out because Groq gave no usable answer for it.'})
            else:
                notes.append({"why": f'{u["match"]}: not reviewed by Groq.'})
    if note:
        notes.append({"why": note})
    return [s for i, s in enumerate(sels) if i not in drop], notes, state


def annotate_rows(con, rows, mode, home_away=None):
    """Mark singles/fixture rows with Groq's verdict (r['ai']). Rows need event_id, label, odds, prob. The first
    MAX_UNITS games are reviewed; rows beyond that get r['ai'] = {'unreviewed': True}."""
    if not active(con):
        return None
    units, cache, rowof = [], {}, {}
    for r in rows:
        eid = r["event_id"]
        if eid in rowof or len(units) >= MAX_UNITS:
            continue
        ev = _event(con, eid)
        if not ev or not r.get("label") or not r.get("odds"):
            continue
        bb = str(ev.get("sport_id") or "") == "sr:sport:2"
        units.append(unit(con, eid, ev, [option(r["label"], ev.get("home"), ev.get("away"), bb, r["odds"], r.get("prob"), r.get("push_prob"))], cache))
        rowof[eid] = r["label"]
    verdicts, note, state = run(con, units, mode, task="slip")
    for r in rows:
        v = verdicts.get(r["event_id"]) if rowof.get(r["event_id"]) == r.get("label") else None
        if v:
            r["ai"] = {"reason": v["reason"], "confidence": v["confidence"], "flag": v["choice"] is None, "agrees": v["choice"] is not None}
        else:
            r["ai"] = {"unreviewed": True, "reason": "", "confidence": "", "flag": False, "agrees": False}
    return note
