"""A short log of what the app is doing in the background (Groq reviews, web lookups, fetches), for the right hand panel."""
import json
import sqlite3
import time

STALE_S = 15 * 60       # a job still marked running after this long is shown as stopped


def _ensure(con):
    con.execute("CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, "
                "title TEXT, detail TEXT, state TEXT, ended INTEGER, games TEXT, seen INTEGER)")
    have = {r[1] for r in con.execute("PRAGMA table_info(activity)")}
    for col, kind in (("games", "TEXT"), ("seen", "INTEGER")):                # a log kept by an older version
        if col not in have:
            con.execute(f"ALTER TABLE activity ADD COLUMN {col} {kind}")


WHAT = {"pick": "For the picks", "slip": "For a slip or a code", "audit": "For a code"}


def looking(games):
    """The games the AI has in front of it now, for the log."""
    return [{"match": g.get("match") or "A game", "said": "", "state": "running"} for g in games]


def decided(games, verdicts):
    """The same games with what the AI said about each."""
    out = []
    for g in games:
        v, opts = verdicts.get(g["id"]), g.get("options") or []
        if not v:
            said, state = "no usable answer yet", "error"
        elif v["choice"] is None:
            said, state = "left out" + (f": {v['reason']}" if v.get("reason") else ""), "out"
        else:
            o = opts[v["choice"]] if v["choice"] < len(opts) else {}
            said, state = f"{o.get('bet') or o.get('say') or o.get('label') or 'a bet'} at {o.get('odds') or 0:.2f}", "done"
        out.append({"match": g.get("match") or "A game", "said": said, "state": state})
    return out


def tell(con, aid, detail):
    """How far a running job is."""
    if aid is None:
        return
    try:
        con.execute("UPDATE activity SET detail = ?, seen = ? WHERE id = ?", (detail, int(time.time()), aid))
        con.commit()
    except sqlite3.OperationalError:
        pass


def start(con, kind, title, detail="", games=None):
    """Log that something started. The log is only for the panel, so a busy database gives None, never an error."""
    try:
        _ensure(con)
        cur = con.execute("INSERT INTO activity(ts, kind, title, detail, state, games) VALUES(?,?,?,?, 'running', ?)",
                          (int(time.time()), kind, title, detail, json.dumps(games) if games else None))
        con.execute("DELETE FROM activity WHERE id <= ?", (cur.lastrowid - 200,))
        con.commit()
        return cur.lastrowid
    except sqlite3.OperationalError:
        return None


def finish(con, aid, state="done", detail=None, games=None):
    if aid is None:
        return
    try:
        con.execute("UPDATE activity SET state = ?, ended = ?, detail = COALESCE(?, detail), games = COALESCE(?, games) WHERE id = ?",
                    (state, int(time.time()), detail, json.dumps(games) if games else None, aid))
        con.commit()
    except sqlite3.OperationalError:
        pass


def stop_running(con):
    """Mark everything still shown as running as stopped (used when the app starts)."""
    try:
        _ensure(con)
        con.execute("UPDATE activity SET state = 'stopped', ended = ? WHERE state = 'running'", (int(time.time()),))
        con.commit()
    except sqlite3.OperationalError:
        pass


def running(con, kind=None, within_s=600):
    try:
        _ensure(con)
    except sqlite3.OperationalError:
        return False
    sql = "SELECT COUNT(*) FROM activity WHERE state = 'running' AND COALESCE(seen, ts) > ?"
    args = [int(time.time()) - within_s]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    return con.execute(sql, args).fetchone()[0] > 0


def recent(con, n=30):
    now = int(time.time())
    try:
        _ensure(con)
        con.execute("UPDATE activity SET state = 'stopped', ended = ? WHERE state = 'running' AND COALESCE(seen, ts) < ?", (now, now - STALE_S))
        con.commit()
    except sqlite3.OperationalError:
        pass
    rows = con.execute("SELECT id, ts, kind, title, detail, state, ended, games FROM activity ORDER BY state = 'running' DESC, id DESC LIMIT ?", (n,)).fetchall()
    return [{**dict(r), "games": json.loads(r["games"]) if r["games"] else []} for r in rows]
