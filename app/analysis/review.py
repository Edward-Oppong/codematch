"""Every pick is decided by a supervisor before it is shown as one.

saved():     the decisions already made for these options (no network, so a page opens at once). A decision also holds when the same bet is
             still on the list and its odds moved little, so a refresh of the odds does not pay for every game again.
complete():  gets a decision for every game that has none. Groq is asked once for a game, and once more only when it skipped it. Its limit a
             minute is sat out (wait). The stand in (council.py) has few requests a day, so it is asked only when Groq is out for longer or
             does not work at all, and once a review.
A game nobody could decide stays undecided. It is never passed off as reviewed.
"""
import json
import sqlite3
import time

from . import council, llm

LONGEST_REST = 20 * 60          # a longer rest than this is not waited for; the page says when to come back
LONGEST_RUN = 90 * 60          # a long list: about 5 games a minute
STAND_IN_AFTER = 180            # Groq's limit a minute is over sooner than this; the stand in is for when its day is used up
SAME_ODDS = 0.05                # a decision holds while the odds of the chosen bet moved less than this
MOVED = "The AI chose this bet earlier. Its odds have hardly moved since."


def _key(con, g, mode, model, task):
    return "done:" + llm._key(g, mode, model, task)


def _same_key(g, mode, model, task):
    return f"same:{g['id']}|{mode}|{model}|{task}|{llm._agent_stamp()}|{g.get('slot') or ''}"


def _still(kept, g):
    """The verdict of an earlier look at this game, put on today's list of options, or None when too much has changed."""
    opts, v = g.get("options") or [], kept["v"]
    if bool((g.get("stats") or {}).get("found")) != kept["stats"]:
        return None                                       # stats came in: worth a new look
    at = {o.get("label"): i for i, o in enumerate(opts) if o.get("label")}
    if v["choice"] is None:
        return v
    i = at.get(kept["label"])
    if i is None or not kept["odds"] or abs(opts[i]["odds"] / kept["odds"] - 1) > SAME_ODDS:
        return None
    cost, pays = [o.get("cost") for o in opts], opts[i].get("outside_pays_pct")
    if i and None not in (cost[i], cost[0]) and cost[i] > cost[0] + llm.DEARER or pays is not None and pays < -2 and (kept.get("pays") is None or kept["pays"] >= -2):
        return None                                       # it became a clearly worse price than it was
    out = {k: x for k, x in v.items() if k != "second"} | {"choice": i}
    if kept.get("second") in at and at[kept["second"]] != i:
        out["second"] = at[kept["second"]]
    if out["reason"] and llm.unfounded(out["reason"], g):
        out["reason"] = MOVED
    return out


def kept_bets(con, ids, mode, slot="", task="pick"):
    """{game id: {label, odds}} of the bets the AI chose lately, so a page can keep showing them while they stand."""
    if not ids or not llm.active(con):
        return {}
    llm._ensure(con)
    model, out = llm.config(con)["model"], {}
    for i in ids:
        row = con.execute("SELECT body FROM llm_cache WHERE key=? AND saved_at>?", (_same_key({"id": i, "slot": slot}, mode, model, task), time.time() - llm.CACHE_SECONDS)).fetchone()
        k = json.loads(row["body"]) if row else {}
        if k.get("label") and k.get("odds"):
            out[i] = {"label": k["label"], "odds": k["odds"]}
    return out


def passed(con, ids, mode, slot="", task="pick"):
    """The games among these that the AI left out lately."""
    if not ids or not llm.active(con):
        return set()
    llm._ensure(con)
    model, out = llm.config(con)["model"], set()
    for i in ids:
        row = con.execute("SELECT body FROM llm_cache WHERE key=? AND saved_at>?", (_same_key({"id": i, "slot": slot}, mode, model, task), time.time() - llm.CACHE_SECONDS)).fetchone()
        if row and (json.loads(row["body"]).get("v") or {}).get("choice", 0) is None:
            out.add(i)
    return out


def saved(con, games, mode, task="pick"):
    """{game id: verdict} of the finished decisions for these games."""
    if not games or not llm.active(con):
        return {}
    out, model, now = {}, llm.config(con)["model"], time.time()
    try:
        llm._ensure(con)
        for g in games:
            row = con.execute("SELECT body, saved_at FROM llm_cache WHERE key = ?", (_key(con, g, mode, model, task),)).fetchone()
            if row and now - (row["saved_at"] or 0) < llm.CACHE_SECONDS:
                out[g["id"]] = json.loads(row["body"])
                continue
            row = con.execute("SELECT body, saved_at FROM llm_cache WHERE key = ?", (_same_key(g, mode, model, task),)).fetchone()
            v = _still(json.loads(row["body"]), g) if row and now - (row["saved_at"] or 0) < llm.CACHE_SECONDS else None
            if v:
                out[g["id"]] = v
    except (sqlite3.OperationalError, ValueError):
        pass                                     # busy or unreadable: those games count as not decided yet
    return out


def _keep(con, games, verdicts, mode, task):
    model, now = llm.config(con)["model"], int(time.time())
    name = lambda g, i: g["options"][i].get("label") if i is not None and i < len(g["options"]) else None
    try:
        for g in games:
            if g["id"] in verdicts:
                v = verdicts[g["id"]]
                got = g["options"][v["choice"]] if v["choice"] is not None else {}
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)", (_key(con, g, mode, model, task), now, json.dumps(v)))
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)", (_same_key(g, mode, model, task), now, json.dumps(
                    {"v": v, "label": got.get("label"), "odds": got.get("odds"), "pays": got.get("outside_pays_pct"), "first": name(g, 0), "second": name(g, v.get("second")),
                     "stats": bool((g.get("stats") or {}).get("found"))})))
        con.commit()
    except sqlite3.OperationalError:
        con.rollback()


def complete(con, games, mode, task="pick", wait=False, progress=None, sleep=time.sleep):
    """({game id: verdict}, note). note says why some games are still undecided, or None when all are done."""
    if not llm.active(con):
        return {}, None
    out, note, started, stuck = saved(con, games, mode, task), None, time.time(), 0

    def take(part, verdicts):
        new = {g["id"]: verdicts[g["id"]] for g in part if g["id"] in verdicts}
        _keep(con, part, new, mode, task)
        out.update(new)
        if progress:
            progress(len(out), len(games))
        return len(new)

    if progress:
        progress(len(out), len(games))
    asked, stood_in = {}, False                               # how often each game was put to Groq in this run
    while True:
        for size in (llm.BATCH, 2):                           # the second time only what it skipped, two at a time
            todo = [g for g in games if g["id"] not in out and asked.get(g["id"], 0) < 2]
            if size == 2:
                todo = [g for g in todo if asked.get(g["id"])]
            for i in range(0, len(todo), size):
                if llm.paused_until(con):
                    break
                part = todo[i:i + size]
                v, note = llm.judge(con, part, mode, task)
                got = take(part, v)
                if llm.paused_until(con):
                    break                                     # not an answer: these keep their turn
                for g in part:
                    asked[g["id"]] = asked.get(g["id"], 0) + 1
                if not got and note:
                    stuck += 1
                    break                                     # no usable answer at all: don't knock for every group
        left = [g for g in games if g["id"] not in out]
        if not left:
            return out, None
        rest = max(0, llm.paused_until(con) - time.time()) if llm.paused_until(con) else 0
        turn = any(asked.get(g["id"], 0) < 2 for g in left)
        soon = wait and turn and rest <= STAND_IN_AFTER and stuck < 2 and time.time() - started < LONGEST_RUN
        if not soon and council.active(con) and not stood_in:
            stood_in, why = True, []
            take(left, council.alone(con, left, mode, task, why))
            left = [g for g in left if g["id"] not in out]
            if not left:
                return out, None
            if why:
                note = f"{note or llm._paused_note(con) or 'Groq gave no usable answer.'} The stand in could not help either ({'; '.join(why)})."
        if not wait or not turn or stuck >= 2 or rest > LONGEST_REST or time.time() - started > LONGEST_RUN:
            return out, note or llm._paused_note(con) or "Some games got no usable answer."
        sleep(max(rest + 1, 5))
