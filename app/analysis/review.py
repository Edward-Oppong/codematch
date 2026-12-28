"""Every pick is decided by a supervisor before it is shown as one.

saved():     the decisions already made for these exact options (no network, so a page opens at once).
complete():  gets a decision for every game that has none. Games Groq skipped, or whose answer did not stand on the facts, are
             asked again two at a time. If Groq can't answer, the stand in (council.py) decides. With wait, a used up free limit is sat out instead of giving up.
A game nobody could decide stays undecided. It is never passed off as reviewed.
"""
import json
import sqlite3
import time

from . import council, llm

LONGEST_REST = 20 * 60          # a longer rest than this is not waited for; the page says when to come back
LONGEST_RUN = 45 * 60


def _key(con, g, mode, model, task):
    return "done:" + llm._key(g, mode, model, task)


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
    except (sqlite3.OperationalError, ValueError):
        pass                                     # busy or unreadable: those games count as not decided yet
    return out


def _keep(con, games, verdicts, mode, task):
    model = llm.config(con)["model"]
    try:
        for g in games:
            if g["id"] in verdicts:
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)",
                            (_key(con, g, mode, model, task), int(time.time()), json.dumps(verdicts[g["id"]])))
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
    while True:
        todo = [g for g in games if g["id"] not in out]
        if not todo:
            return out, None
        got = 0
        for i in range(0, len(todo), llm.BATCH):              # batch by batch, so each finished one is kept and counted
            part = todo[i:i + llm.BATCH]
            v, note = llm.judge(con, part, mode, task)
            got += take(part, v)
            if llm.paused_until(con):
                break
        left = [g for g in todo if g["id"] not in out]
        for i in range(0, len(left), 2):                      # skipped or unclear: asked again, two at a time
            if llm.paused_until(con):
                break
            part = left[i:i + 2]
            v, note = llm.judge(con, part, mode, task, final=True)
            got += take(part, v)
            if not v and note:
                break                                         # Groq can't answer at all: don't knock for every pair
        left = [g for g in todo if g["id"] not in out]
        if left and council.active(con):                      # Groq can't: the stand in decides
            why = []
            got += take(left, council.alone(con, left, mode, task, why))
            if why:
                note = f"{note or 'Groq gave no usable answer.'} The stand in could not help either ({'; '.join(why)})."
        if all(g["id"] in out for g in games):
            return out, None
        rest = llm.paused_until(con) - time.time() if llm.paused_until(con) else 0
        stuck = 0 if got else stuck + 1
        if not wait or rest > LONGEST_REST or time.time() - started > LONGEST_RUN or (not rest and stuck >= 2):
            return out, note or "Some games got no usable answer."
        sleep(max(rest + 1, 5))
