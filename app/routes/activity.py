"""The right hand panel: what the app is doing now (fetching, stats, Groq, web lookups), as JSON, and the background review."""
import hashlib
import logging
import threading
import time

from flask import Blueprint, current_app, jsonify, redirect, request, url_for

from .. import store
from ..analysis import activity, council, llm, review, today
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


def _listening(con):
    from .bridge import listening
    return listening(con)


def _resume_after_rest(con):
    """When Groq's rest is over, review the games it had to leave, once. The panel asks for the feed every few
    seconds while it is open, so the retry happens without anyone pressing anything."""
    st = store.settings(con)
    if not st.get("groq_retry_pending") or llm.paused_until(con) or not llm.active(con) or _STATE["now"] or activity.running(con, "groq"):
        return
    job = st.get("review_left")
    store.save_settings(con, groq_retry_pending=False, review_left=None)
    if job:                                                      # only the page that was left unfinished, not every game of both sports
        if current_app.config.get("TESTING"):
            warm(current_app.config["DB_PATH"], job["sport"], job["mode"], job["start"], job["end"], job["f"])
        else:
            request_review(current_app._get_current_object(), [job], again=True)


def _tidy(db_path):
    con = connect(db_path)
    try:
        games, codes = store.tidy(con)
        if games or codes:
            activity.finish(con, activity.start(con, "tidy", "Daily cleaning"), "done", f"{games} finished games and {codes} finished codes cleared. Scores and results stay.")
    except Exception:
        logging.getLogger("codematch").exception("The daily cleaning stopped")
    finally:
        con.close()


def _tidy_daily(con):
    """Once a day, never while something is being fetched or decided."""
    from .bridge import _job
    st, j = store.settings(con), _job(con) or {}
    if current_app.config.get("TESTING") or time.time() - (st.get("tidied_at") or 0) < 86400 or _STATE["now"] or j.get("status") in ("waiting", "fetching"):
        return
    store.save_settings(con, tidied_at=int(time.time()))
    threading.Thread(target=_tidy, args=(current_app.config["DB_PATH"],), daemon=True).start()


@bp.get("/activity")
def feed():
    con = get_db()
    try:
        _tidy_daily(con)
    except Exception:
        pass
    try:
        _resume_after_rest(con)
    except Exception:
        pass                                     # a retry is a convenience; the feed must always answer
    cfg = llm.config(con)
    st = store.settings(con)
    return jsonify(
        job=_fetch_job(con), items=activity.recent(con),
        groq={"state": "off" if not cfg["key"] else ("paused" if not cfg["on"] else "on"), "strict": cfg["strict"],
              "model": cfg["model"],
              "paused_until": int(llm.paused_until(con)) or None},
        cover=st.get("last_cover"), listening=_listening(con), now=int(time.time()), stats_pass=_stats_pass(con))


class Superseded(Exception):
    """The person asked for another list, so the free limit goes to that one."""


def warm(db_path, sport, mode, start_ms, end_ms, f=None, wait=False, progress=None, sleep=time.sleep):
    """Have every game of one sport decided and the answers saved. Returns why some are undecided, or None."""
    from . import simple
    con = connect(db_path)
    if llm.paused_until(con) and not wait and not council.active(con):
        con.close()
        return "Groq's free limit is used up for now."
    aid = None

    def ask(sheets):
        nonlocal aid                             # a list with nothing to decide leaves no line in the panel
        aid = activity.start(con, "groq", "Reviewing every game", f"{'Basketball' if sport == 'bb' else 'Football'}")

        def tell(done, total):
            activity.tell(con, aid, f"{'Basketball' if sport == 'bb' else 'Football'}: {done} of {total} games decided")
            if progress:
                progress(done, total)
        return review.complete(con, sheets, mode, wait=wait, progress=tell, sleep=sleep)
    try:
        f = f or simple.filters_for(con, sport)
        games = simple.find(con, sport, start_ms, end_ms, f)
        plan, _, facts, verdicts, note = simple.decide(con, sport, mode, games, f, ask)
        left = sum(1 for v in verdicts.values() if v["choice"] is None)
        undecided = len(facts) - len(verdicts)
        store.save_settings(con, review_left={"sport": sport, "mode": mode, "start": start_ms, "end": end_ms, "f": f} if undecided and llm.paused_until(con) else None)
        if aid:
            activity.finish(con, aid, "error" if undecided else "done",
                            f"{len(verdicts)} of {len(facts)} games decided, {left} left out" + (f". {note}" if note else ""))
        return note if undecided else None
    except Exception as e:                       # the panel shows the failure; undecided games stay undecided
        if isinstance(e, Superseded):
            activity.finish(con, aid, "done", "Stopped here: another list was asked for. What was decided is kept.")
            return None
        logging.getLogger("codematch").exception("Review failed")
        aid = aid or activity.start(con, "groq", "Reviewing every game", f"{'Basketball' if sport == 'bb' else 'Football'}")
        activity.finish(con, aid, "error", f"Stopped: {type(e).__name__}")
        return "The review stopped because of a fault in the app."
    finally:
        con.close()


# One review at a time in this process. A newer request (other filters, say) goes next; what is done is saved either way.
_LOCK = threading.Lock()
_STATE = {"want": [], "now": None, "done": 0, "total": 0, "last": {}, "stop": None}
AGAIN_S = 180           # after a review that could not finish, a page load does not start the same one again this soon


def _page_of(job):
    """Value Singles or Markets of one sport: a newer list of the same page replaces the older one."""
    f = job["f"] or {}
    return job["sport"], bool(f.get("each") or f.get("mids"))


def _name(job):
    return repr((job["sport"], job["mode"], job["start"] // 86400000, job["end"], sorted((job["f"] or {}).items(), key=str)))


def job_id(job):
    """A short name for a page to ask about its own list."""
    return hashlib.md5(_name(job).encode()).hexdigest()[:12]


def _work(db_path):
    def progress(done, total):
        _STATE.update(done=done, total=total)
        if _STATE["stop"] and _STATE["stop"] == _STATE["now"]:
            raise Superseded

    def rest(seconds):
        """Sit out Groq's limit, but look up now and then: the person may want another list by now."""
        end = time.time() + seconds
        while time.time() < end:
            if _STATE["stop"] and _STATE["stop"] == _STATE["now"]:
                raise Superseded
            time.sleep(min(1, max(0, end - time.time())))
    while True:
        with _LOCK:
            if not _STATE["want"]:
                _STATE["now"] = None
                return
            job = _STATE["want"].pop(0)
            _STATE.update(now=_name(job), id=job_id(job), done=0, total=0, stop=None)
        mine = _STATE["now"]
        note = warm(db_path, job["sport"], job["mode"], job["start"], job["end"], job["f"], wait=True, progress=progress, sleep=rest)
        _STATE["last"][_name(job)] = (time.time(), note)
        with _LOCK:                                                # the list of another page went first: this one is finished after it
            if _STATE["stop"] == mine and _page_of(job) not in [_page_of(j) for j in _STATE["want"]]:
                _STATE["want"].append(job)


def request_review(app, jobs, again=False):
    """Queue reviews [{sport, mode, start, end, f}] and start working if nothing is running. True when one is under way."""
    with _LOCK:
        fresh = []
        for job in jobs:
            t, note = _STATE["last"].get(_name(job), (0, None))
            if _name(job) == _STATE["now"] or (note and not again and time.time() - t < AGAIN_S):
                continue
            fresh.append(job)
        names = {_name(j) for j in fresh}
        pages = {_page_of(j) for j in fresh}                      # one list a page: the newest is the one he is looking at
        _STATE["want"] = (fresh + [j for j in _STATE["want"] if _name(j) not in names and _page_of(j) not in pages])[:4]
        if fresh and _STATE["now"]:
            _STATE["stop"] = _STATE["now"]
        if _STATE["now"] is None and _STATE["want"]:
            _STATE["now"] = "starting"
            threading.Thread(target=_work, args=(app.config["DB_PATH"],), daemon=True).start()
        return _STATE["now"] is not None


def why_undecided(job):
    return _STATE["last"].get(_name(job), (0, None))[1]


@bp.get("/review/status")
def review_status():
    con, ask = get_db(), request.args.get("job")
    with _LOCK:                                              # one look at it all, so a list between queued and started never reads as gone
        now, own, want = _STATE["now"], _STATE.get("id"), [job_id(j) for j in _STATE["want"]]
        done, total = _STATE["done"], _STATE["total"]
    busy = now is not None or bool(want)
    mine = not ask or now is not None and own == ask
    queued = bool(ask) and ask in want
    return jsonify(running=busy and mine or queued, waiting=queued and not mine, other=busy and not mine and not queued, done=done if mine else 0,
                   total=total if mine else 0, paused_until=int(llm.paused_until(con)) or None)


# The AI works for the page he opens, by itself, and goes on until that is done, whatever page or site he is on then. A page he never opened asks it nothing
# (Eddie, 1 Jan 2027).
_OFFERED = {}                   # {short name: list}, the lists that pages have shown with a button


def offer(job):
    """A page shows this list: remember it for its button. True when the AI is at work on it already."""
    _OFFERED[job_id(job)] = job
    for k in list(_OFFERED)[:-50]:
        _OFFERED.pop(k, None)
    with _LOCK:
        return _STATE["now"] == _name(job) or _name(job) in [_name(j) for j in _STATE["want"]]


_WORK = {}                      # {name: {on, left, note, ended}}: the AI checking one slip or a few codes, beside the big lists


def work_on(name, fn, again=False):
    """Have fn(con, tell) run in the background, once at a time for each name. tell(left) says how many picks are still to come; what fn returns is why it
    could not finish, or None. Returns {on, left, note}. One that could not finish is not started again by a page load for a while."""
    got, app = _WORK.get(name), current_app._get_current_object()
    if got and (got["on"] or not again and time.time() - got["ended"] < (AGAIN_S if got["note"] else 10)):       # one that finished starts soon again when new stats are in
        return got
    for k in [k for k, v in _WORK.items() if not v["on"] and time.time() - v["ended"] > 3600]:
        _WORK.pop(k)
    got = _WORK[name] = {"on": True, "left": None, "note": None, "ended": 0}

    def run():
        con = connect(app.config["DB_PATH"])
        try:
            with app.app_context():
                got["note"] = fn(con, lambda left: got.update(left=left))
        except Exception:
            logging.getLogger("codematch").exception("The AI check stopped")
            got["note"] = "The check stopped because of a fault in the app."
        finally:
            con.close()
            got.update(on=False, ended=time.time())
    if app.config.get("TESTING"):
        run()
    else:
        threading.Thread(target=run, daemon=True).start()
    return got


@bp.get("/review/work")
def work_status():
    return jsonify(**(_WORK.get(request.args.get("name") or "") or {"on": False, "left": None, "note": None}))


@bp.post("/review/start")
def review_start():
    """The person tells the AI to start, or to try again."""
    from . import now_ms, simple
    con = get_db()
    back = request.args.get("back") or ""
    if request.args.get("job"):                          # the page asks for its own list again, with whatever was chosen on it
        if request.args["job"] in _OFFERED and llm.active(con):
            request_review(current_app._get_current_object(), [_OFFERED[request.args["job"]]], again=True)
        return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("simple.today_page"))
    sport, mode, _, date_val = simple._choices(con)
    date_val = date_val or simple.usual_days(con, sport)
    f = simple.filters_for(con, sport)
    start_ms, end_ms = simple._window("custom" if date_val else f["days"], date_val)
    job = {"sport": sport, "mode": mode, "start": max(start_ms, now_ms()), "end": end_ms, "f": f}
    if llm.active(con):
        if current_app.config.get("TESTING"):
            warm(current_app.config["DB_PATH"], sport, mode, job["start"], end_ms, f)
        else:
            request_review(current_app._get_current_object(), [job], again=True)
    return redirect(url_for("simple.today_page", sport=sport, mode=mode, date=date_val or None))
