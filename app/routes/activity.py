"""The right hand panel: what the app is doing now (fetching, stats, Groq, web lookups), as JSON, and the background review."""
import threading
import time

from flask import Blueprint, current_app, jsonify, redirect, request, url_for

from .. import store
from ..analysis import activity, choice, llm, today
from ..db import connect, get_db

bp = Blueprint("activity", __name__)


def _fetch_job(con):
    """The booking-button job in progress or just finished, in a form the panel can show."""
    from .bridge import STATS_SKIPPED, _job, stats_skipped, summary
    j = _job(con)
    if not j:
        return None
    ended = j.get("finished") or 0
    if j.get("status") not in ("waiting", "fetching") and (not ended or time.time() - ended > 600):
        return None
    try:
        text = summary(j) if j.get("status") == "done" else ""
    except Exception:
        text = ""
    return {"label": j.get("label") or "Fetch", "status": j.get("status"),
            "received": j.get("sr_received", 0) if j.get("stats_job") else j.get("received", 0),
            "total": len(j.get("requests") or []), "stats_received": j.get("sr_received", 0),
            "stats_total": len(j.get("sr_queued") or []), "stats_job": bool(j.get("stats_job")),
            "games": sum(1 for r in j.get("requests") or [] if "/stats_match_stats/" in (r.get("url") or "")), "stats_empty": j.get("sr_empty", 0), "failed": j.get("failed", 0), "summary": text,
            "stats_note": STATS_SKIPPED if stats_skipped(j) else None,
            "problems": _problems(j)}


def _problems(j):
    """The different reasons things could not be read, with how many each, so a number like '45 could not be read'
    is never left unexplained."""
    seen = {}
    for ok, m in j.get("msgs") or []:
        if not ok:
            k = " ".join(str(m).split())[:110]
            seen[k] = seen.get(k, 0) + 1
    return [f"{n} x {k}" for k, n in sorted(seen.items(), key=lambda t: -t[1])[:4]]


def _stats_pass(con):
    from .bridge import stats_pass_until
    t = stats_pass_until(con)
    return int(t) if t else None


def _resume_after_rest(con):
    """When Groq's rest is over, review the games it had to leave, once. The panel asks for the feed every few
    seconds while it is open, so the retry happens without anyone pressing anything."""
    st = store.settings(con)
    if not st.get("groq_retry_pending") or llm.paused_until(con) or not llm.active(con) or activity.running(con, "groq"):
        return
    store.save_settings(con, groq_retry_pending=False)
    review_after_fetch(current_app._get_current_object(), con)


@bp.get("/activity")
def feed():
    con = get_db()
    try:
        _resume_after_rest(con)
    except Exception:
        pass                                     # a retry is a convenience; the feed must always answer
    cfg = llm.config(con)
    st = store.settings(con)
    return jsonify(
        job=_fetch_job(con), items=activity.recent(con),
        groq={"state": "off" if not cfg["key"] else ("paused" if not cfg["on"] else "on"), "strict": cfg["strict"],
              "research": cfg["research"], "model": cfg["model"],
              "paused_until": int(llm.paused_until(con)) or None},
        cover=st.get("last_cover"), now=int(time.time()), stats_pass=_stats_pass(con))


def warm(db_path, sport, mode, start_ms, end_ms):
    """Review every upcoming game of one sport and save the answers, so the pages open already reviewed."""
    from . import simple
    con = connect(db_path)
    if llm.paused_until(con):
        con.close()
        return
    aid = activity.start(con, "groq", "Reviewing every game", f"{'Basketball' if sport == 'bb' else 'Football'}, {mode}")
    try:
        f = simple.filters_for(con, sport)
        games = today.games_with_candidates(con, sport, start_ms, end_ms, today.settled_calibration(con),
                                            families=choice.FAMILIES[sport], tids=f["tid"])
        plan, _ = choice.plan(games, mode, f)
        facts = [simple._facts(con, g, short, sport == "bb") for g, short in plan]
        simple._with_research(con, facts, rounds=6)
        verdicts, note = llm.judge(con, facts, mode)
        left = sum(1 for v in verdicts.values() if v["choice"] is None)
        activity.finish(con, aid, "error" if (note and not verdicts) else "done",
                        f"{len(facts)} games looked at, {len(verdicts)} decided, {left} left out" + (f". {note}" if note else ""))
    except Exception as e:                       # the panel shows the failure; the page still works on the plain rules
        activity.finish(con, aid, "error", f"Stopped: {type(e).__name__}")
    finally:
        con.close()


def review_after_fetch(app, con):
    """When a fetch finishes, review the next three days of both sports in the background, so Today opens already
    reviewed. Does nothing without a working Groq setup, or while a review is already running."""
    from . import now_ms, simple
    if not llm.active(con) or activity.running(con, "groq") or llm.paused_until(con):
        return False
    mode = store.settings(con).get("mode", "safe")
    start_ms, end_ms = simple._window("3", "")
    jobs = [(app.config["DB_PATH"], sp, mode, max(start_ms, now_ms()), end_ms) for sp in ("fb", "bb")]

    def both():
        for a in jobs:
            warm(*a)
    if app.config.get("TESTING"):
        both()
    else:
        threading.Thread(target=both, daemon=True).start()
    return True


@bp.post("/review/start")
def review_start():
    from . import now_ms, simple
    con = get_db()
    sport, mode, days, date_val = simple._choices(con)
    back = url_for("simple.today_page", sport=sport, mode=mode, days=days, date=date_val or None)
    if not llm.active(con) or activity.running(con, "groq") or llm.paused_until(con):
        return redirect(back)
    start_ms, end_ms = simple._window(days, date_val)
    args = (current_app.config["DB_PATH"], sport, mode, max(start_ms, now_ms()), end_ms)
    if current_app.config.get("TESTING"):
        warm(*args)
    else:
        threading.Thread(target=warm, args=args, daemon=True).start()
    return redirect(back)
