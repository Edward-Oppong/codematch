"""A short log of what the app is doing in the background (Groq reviews, web lookups, fetches), for the right hand panel."""
import time

STALE_S = 15 * 60       # a job still marked running after this long is shown as stopped


def _ensure(con):
    con.execute("CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, "
                "title TEXT, detail TEXT, state TEXT, ended INTEGER)")


def start(con, kind, title, detail=""):
    _ensure(con)
    cur = con.execute("INSERT INTO activity(ts, kind, title, detail, state) VALUES(?,?,?,?, 'running')",
                      (int(time.time()), kind, title, detail))
    con.execute("DELETE FROM activity WHERE id <= ?", (cur.lastrowid - 200,))
    con.commit()
    return cur.lastrowid


def finish(con, aid, state="done", detail=None):
    if aid is None:
        return
    con.execute("UPDATE activity SET state = ?, ended = ?, detail = COALESCE(?, detail) WHERE id = ?",
                (state, int(time.time()), detail, aid))
    con.commit()


def running(con, kind=None, within_s=600):
    _ensure(con)
    sql = "SELECT COUNT(*) FROM activity WHERE state = 'running' AND ts > ?"
    args = [int(time.time()) - within_s]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    return con.execute(sql, args).fetchone()[0] > 0


def recent(con, n=14):
    _ensure(con)
    now = int(time.time())
    con.execute("UPDATE activity SET state = 'stopped', ended = ? WHERE state = 'running' AND ts < ?", (now, now - STALE_S))
    con.commit()
    rows = con.execute("SELECT id, ts, kind, title, detail, state, ended FROM activity ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    return [dict(r) for r in rows]
