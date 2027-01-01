"""The supervisor: Groq decides last, on every output, before the person sees or uses it.

Every page that shows picks, and every route that turns picks into a booking code, sends its picks through here.
Groq keeps a pick, swaps it for the other option on offer, or leaves it out. It only chooses among options the program
already priced and checked. If Groq is off, has no key, or fails, the pick is shown as "Not reviewed", never as approved.
"""
import json
import time

from .. import store
from . import council, dossier, guide, llm, words, today

MAX_UNITS = 16          # most games Groq reviews in one page load, which keeps a load inside Groq's free rate limit


def active(con):
    return llm.active(con)


def option(label, home, away, bb, odds, prob, push=0.0, con=None, bet=None):
    """One option for the AI, in plain words and plain numbers. bet: its {mid, spec, odesc}, when known, for what has to happen to win."""
    out = {"say": words.plain_pick(label, home, away, bb), "label": label, "odds": round(float(odds), 2)}
    if prob:
        out["bookmaker_chance"] = round(float(prob), 3)
    if odds:
        out["break_even"] = round((1.0 - float(push or 0)) / float(odds), 3)
    if con is not None and bet and bet.get("mid"):
        when = guide.wins_when(con, {**bet, "label": label}, home or "Home", away or "Away", bb)[0]
        if when and when != out["say"]:
            out["wins_when"] = when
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
    seen = {"odds_say": dossier.picture(con, eid, "sr:sport:2" if bb else "sr:sport:1")}
    return {"id": str(uid), **{k: v for k, v in seen.items() if v}, "match": f'{ev.get("home")} v {ev.get("away")}', "tournament": ev.get("tournament"),
            "kickoff": ev.get("start_ms"), "basis": "prices and stats" if cache[eid].get("found") else "prices only",
            "stats": cache[eid], "options": options}


def run(con, units, mode, task="pick", max_units=MAX_UNITS):
    """({unit id: verdict}, page note or None, state). state is 'off', 'reviewed' or 'error'."""
    if not units:
        return {}, None, "reviewed" if active(con) else "off"
    if not active(con):
        return {}, None, "off"
    units = units[:max_units]
    verdicts, note = llm.judge(con, units, mode, task)
    left = [u for u in units if u["id"] not in verdicts]
    if left and council.active(con):                       # Groq can't: the stand in decides
        verdicts = {**verdicts, **council.alone(con, left, mode, task)}
        note = None if all(u["id"] in verdicts for u in units) else note
    state = "error" if (note and not verdicts) else "reviewed"
    return verdicts, note, state


def _event(con, eid):
    got = store.get_event(con, eid)
    return {**got[0], "event_id": eid} if got else None


APPROVED_SECONDS = 6 * 3600      # how long a decision shown on a page still stands when the pick goes into a code
APPROVED_MOVE = 0.05             # and how far its odds may have moved since


def _ok_key(s):
    return f"ok:{s['eventId']}|{s['marketId']}|{s.get('specifier') or ''}|{s['outcomeId']}"


def remember_approved(con, picks):
    """Picks a supervisor has just kept, [(selection, odds)], so making a code from them does not ask about them again."""
    now = int(time.time())
    con.executemany("INSERT OR REPLACE INTO blobs VALUES(?,?,?,?,?,?)",
                    [(_ok_key(s), "meta", now, 0, "", json.dumps({"odds": o, "ts": now})) for s, o in picks if s])
    con.execute("DELETE FROM blobs WHERE key LIKE 'ok:%' AND saved_at<?", (now - APPROVED_SECONDS,))
    con.commit()


def _approved(con, sel, pick):
    got = store.get_blob(con, _ok_key(sel))
    if not got or not pick or not pick.get("odds") or time.time() - got[0]["ts"] > APPROVED_SECONDS:
        return False
    return abs(pick["odds"] / got[0]["odds"] - 1) <= APPROVED_MOVE


def why_empty(vetted, state):
    """What to tell the person when no ticked pick is left for a code."""
    whys = "; ".join(n["why"] for n in vetted)
    return whys if state == "error" else "The supervisor left out every ticked pick: " + whys


def vet_selections(con, sels, mode):
    """The last check before a booking code is made. Returns (kept selections, notes [{why}], state). Picks a supervisor already kept on
    a page stand, unless their odds moved. The rest are asked about: one Groq flags is taken out and named in the notes."""
    if not sels or not active(con):
        return sels, [], "off"
    done = {i for i, (s, p) in enumerate(zip(sels, store.find_picks(con, sels))) if _approved(con, s, p)}
    if not done:
        return _ask(con, sels, mode)
    rest = [s for i, s in enumerate(sels) if i not in done]
    kept, notes, state = _ask(con, rest, mode) if rest else ([], [], "reviewed")
    kept = {id(s) for s in kept}
    return [s for i, s in enumerate(sels) if i in done or id(s) in kept], notes, state


def _ask(con, sels, mode):
    picks = store.find_picks(con, sels)
    units, cache, blind = [], {}, set()
    for i, (s, p) in enumerate(zip(sels, picks)):
        ev = _event(con, s["eventId"])
        if not ev or not p:
            if today.STRONG:
                blind.add(i)
            continue
        bb = str(ev.get("sport_id") or "") == "sr:sport:2"
        units.append(unit(con, f"{s['eventId']}#{i}", ev, [option(p["label"], ev.get("home"), ev.get("away"), bb, p["odds"], p["prob"], p.get("push_prob"), con, p)], cache))
    verdicts, note, state = run(con, units, mode, task="slip", max_units=80)
    strict = llm.config(con)["strict"]
    if state == "error":
        if strict:
            until = llm.paused_until(con)
            why = (f"Groq's free limit is used up until about {time.strftime('%H:%M', time.localtime(until))}" if until else
                   "Groq did not answer")
            n = len(sels)
            return [], [{"why": f"{n} ticked pick{'s have' if n != 1 else ' has'} not been checked by the supervisor, so {'they' if n != 1 else 'it'} can't go into a code yet. "
                                f"{why}. Try again after that, or turn off strict review in Settings to make codes without the check."}], state
        return sels, [{"why": f"Groq could not review these picks ({note or 'no answer'}), so they were not reviewed."}], state
    drop, notes = set(blind), [{"why": "One pick is of a game that is not saved here, so the AI could not check it and it was left out."} for _ in blind]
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
