"""The link between the CodeMatch bookmark button on sportybet.com and this app.

1. A page in the app queues what to fetch (POST /bridge/queue, from the app itself).
2. On sportybet.com the user clicks the bookmark button. It reads the queue (GET /bridge/job), fetches each item
   with the user's own SportyBet session, posts each response here (POST /bridge/import) and finishes with
   POST /bridge/done.
3. The app page watches GET /bridge/status and shows what was imported.

Only the bookmark button can use steps 2: every call must carry this app's secret key and come from a
sportybet.com page. Responses go through the same importer as uploaded files.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

from urllib.parse import parse_qsl, urlencode, urlparse

from flask import Blueprint, abort, current_app, jsonify, redirect, request, url_for

from .. import store
from ..db import get_db
from ..sources.sportybet import importer

bp = Blueprint("bridge", __name__, url_prefix="/bridge")
SPORTYBET = re.compile(r"^https://([a-z0-9-]+\.)*sportybet\.com$")
_KEY_LOCK = threading.Lock()


def is_key_pinned() -> bool:
    return bool((os.environ.get("CODEMATCH_BRIDGE_KEY") or "").strip())


def key(con):
    """This app's secret key for the bookmark button.

    Uses CODEMATCH_BRIDGE_KEY if set in environment (recommended on Render/ephemeral hosts so
    restarts never invalidate the bookmark), then the DB-stored key, then a deterministic key
    derived from CODEMATCH_SECRET when customized, and finally a single atomic random key.
    """
    env_key = (os.environ.get("CODEMATCH_BRIDGE_KEY") or "").strip()
    if env_key:
        return env_key
    k = store.settings(con).get("bridge_key")
    if k:
        return k
    with _KEY_LOCK:
        con.execute("BEGIN IMMEDIATE")
        try:
            k = store.settings(con).get("bridge_key")
            if not k:
                env_secret = (os.environ.get("CODEMATCH_SECRET") or "").strip()
                if env_secret and env_secret != "dev-only-change-me":
                    digest = hmac.new(env_secret.encode("utf-8"), b"codematch-bridge-key", hashlib.sha256).hexdigest()
                    k = digest[:24]
                else:
                    k = secrets.token_urlsafe(18)
                store.save_settings(con, bridge_key=k)
            return k
        except Exception:
            con.rollback()
            raise


@bp.after_request
def cors(resp):
    origin = request.headers.get("Origin", "")
    if SPORTYBET.match(origin) or origin in ("null", ""):
        resp.headers["Access-Control-Allow-Origin"] = origin if origin and origin != "null" else "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        req_headers = request.headers.get("Access-Control-Request-Headers", "content-type")
        resp.headers["Access-Control-Allow-Headers"] = req_headers or "content-type"
        resp.headers["Access-Control-Allow-Private-Network"] = "true"     # Chrome's local-network check
        resp.headers["Access-Control-Max-Age"] = "600"
    resp.headers["Vary"] = "Origin"
    return resp


@bp.errorhandler(403)
def forbidden(e):
    return jsonify({"error": "Forbidden: call must originate from sportybet.com with a valid key"}), 403


@bp.errorhandler(400)
def bad_request(e):
    return jsonify({"error": "Bad request"}), 400


@bp.errorhandler(500)
def server_error(e):
    return jsonify({"error": "Server error"}), 500


def _from_button(con):
    """The call must come from a sportybet.com page and carry the key."""
    if not SPORTYBET.match(request.headers.get("Origin", "")):
        abort(403)
    if not hmac.compare_digest(request.args.get("k", ""), key(con)):
        abort(403)


def _from_app():
    """Calls that change the queue must come from this app's own pages."""
    origin = request.headers.get("Origin")
    if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
        abort(403)


_JOB_LOCK = threading.Lock()


def _job(con):
    r = store.get_blob(con, "bridge_job")
    return r[0] if r else None


def _save(con, job):
    store.put_blob(con, "bridge_job", "meta", job)


def _start(con, job):
    """Save a NEW fetch. Stats lined up by an earlier fetch are dropped first, so nothing old rides along."""
    store.put_blob(con, "sr_pending", "meta", {"urls": []})
    _save(con, job)


def clear_leftovers(con):
    """Everything a fetch leaves behind: the waiting or running job, stats lined up for later, and the 'asked for
    stats' marks. Saved games, stats and answers stay; only the queue is emptied."""
    con.execute("DELETE FROM blobs WHERE key IN ('bridge_job', 'sr_pending', 'button_heard') OR key LIKE 'sr_asked:%'")
    con.commit()


def start_clean(db_path):
    """Called once when the app starts: a fetch from the last run is over, so nothing of it may carry on. Work the
    panel still shows as running died with the old process and is marked stopped, so it can't block a new review."""
    from ..analysis import activity
    from ..db import connect
    con = connect(db_path)
    try:
        clear_leftovers(con)
        activity.stop_running(con)
    finally:
        con.close()


STOPPED = "This fetch was stopped in CodeMatch, so nothing more from it was saved. Start a new fetch there."


def _is_stopped(con, job_id):
    """True when a SportyBet tab still sends answers for a fetch that was reset, replaced by a newer one, or cut off
    by a restart. Its answers are not saved and bring no further requests."""
    if not job_id or job_id == "adhoc":
        return False
    j = _job(con)
    return not j or j["id"] != job_id or j["status"] == "cancelled"


@bp.post("/reset")
def reset():
    """The Reset fetch button: empty the queue, then go back to the page it was pressed on."""
    _from_app()
    clear_leftovers(get_db())
    ref = urlparse(request.referrer or "")
    if ref.netloc and ref.netloc != request.host:
        return redirect(url_for("simple.today_page", reset="done"))
    q = [(k, v) for k, v in parse_qsl(ref.query) if k != "reset"] + [("reset", "done")]
    return redirect((ref.path or url_for("simple.today_page")) + "?" + urlencode(q))


def _update_job(con, job_id, fn):
    """Atomically read-modify-write bridge_job so concurrent bookmarklet workers (C=4) never clobber
    each other's fetched/msgs/received updates."""
    with _JOB_LOCK:
        con.execute("BEGIN IMMEDIATE")
        try:
            if _is_stopped(con, job_id):         # reset or replaced while this answer was being read
                con.rollback()
                return None, None
            j = _current_or_adhoc(con, job_id)
            res = fn(j)
            _save(con, j)
            return j, res
        except Exception:
            con.rollback()
            raise


MAX_FOLLOW = 60      # games fetched after a Code Hub list, at most (1.5 s each)


def make_job(con, label, requests_, check=None, follow=None):
    """Queue a fetch for the bookmark button. Only sportybet.com addresses are ever queued. Returns the job, or
    None when there's nothing to fetch. check: the picks of a code being made, with the odds they had when it was
    built, to compare with the odds fetched just before making it."""
    reqs = [r for r in requests_ or [] if isinstance(r, dict) and str(r.get("url", "")).startswith(
        "https://www.sportybet.com/")]
    if not reqs:
        return None
    job = {"id": secrets.token_hex(6), "label": str(label or "")[:120], "requests": reqs,
           "created": int(time.time()), "status": "waiting", "received": 0, "failed": 0, "msgs": []}
    if check:
        job["check"] = check
    if follow:
        job["follow"] = follow
    _start(con, job)
    return job


def _follow_hub(con, j, text):
    """After a Code Hub list arrives, the games in its codes that aren't fully imported yet and haven't started,
    as more requests for the button to run in the same trip."""
    from ..sources.sportybet import snippets
    from ..sources.sportybet.parse import classify, parse_hub
    from . import now_ms
    try:
        obj = json.loads(text, strict=False)
    except ValueError:
        return []
    if classify(obj) != "hub":
        return []
    queued = set(j.setdefault("followed", []))
    games = {}
    for c in parse_hub(obj)[0]:
        for l in c["sels"]:
            if (l["start_ms"] or 0) > now_ms() and l["event_id"] not in queued:
                games.setdefault(l["event_id"], l["match"])
    if not games:
        return []
    full = {r["event_id"] for r in con.execute(
        f"SELECT event_id FROM events WHERE n_markets >= 100 AND event_id IN ({','.join('?' * len(games))})",
        list(games))}
    room = MAX_FOLLOW - len(queued)
    todo = [(e, m) for e, m in games.items() if e not in full][:max(0, room)]
    if not todo:
        return []
    add = snippets.events_snippet(todo).requests
    j["followed"] = list(queued | {e for e, _ in todo})
    j["requests"] += add
    return add


def _follow_top_leagues(j, text):
    """After the league list arrives on a first fetch, the top leagues in it, for the same trip."""
    from ..sources.sportybet import snippets
    from ..sources.sportybet.parse import classify
    from .leagues import top_leagues
    try:
        obj = json.loads(text, strict=False)
        if j.get("followed") or classify(obj) != "directory":
            return []
        top = top_leagues(obj)
    except (ValueError, KeyError, IndexError, TypeError):
        return []
    if not top:
        return []
    add = list(snippets.leagues_snippet(top).requests)
    j["followed"] = [t for t, _ in top]
    j["requests"] += add
    j["msgs"].append([True, f"Fetching the {len(top)} top leagues"])
    return add


MAX_TICKED_STATS = 30
MAX_STATS_QUEUE = 1500    # the most stats requests one fetch may line up, whatever the answers ask for
BIG_FETCH = 30            # above this many games, only the stats below are asked for
BIG_LEAGUE_FETCH = 100    # the same for a league fetch, which counts the games with a fair price
CORE_STATS = {"match_info", "stats_match_stats", "stats_team_lastx", "stats_team_versusrecent", "stats_season_tables", "stats_season_uniqueteamstats", "stats_season_fixtures"}


@bp.post("/stats-queue")
def stats_queue():
    """One job that fetches the stats of every upcoming game in a window: Today, Value Singles and the rest read the
    same saved stats, so this is the one way to get them all. Needs the stats pass (see stats_pass_until)."""
    _from_app()
    from . import now_ms
    from .simple import _window
    con = get_db()
    sport = request.form.get("sport") or "all"
    start_ms, end_ms = _window(request.form.get("days") or "3", request.form.get("date") or "")
    now_s, add, already = int(time.time()), [], set()
    for sp, sid in (("fb", "sr:sport:1"), ("bb", "sr:sport:2")):
        if sport not in ("all", sp):
            continue
        imported = {l["tournament_id"] for l in store.imported_leagues(con, sport_id=sid)}
        for g in store.list_events(con, max(start_ms, now_ms()), end_ms, sorted(imported) or None, sport_id=sid)[:120]:
            _sr_queue_event_dict(con, {"homeTeamName": g["home"], "awayTeamName": g["away"], "eventId": g["event_id"],
                                       "estimateStartTime": g["start_ms"]}, now_s, already, add)
    if not add:
        return jsonify(error="Stats for these games are already up to date, or no games are saved yet. Fetch the league games first."), 400
    notes = []
    if not stats_pass_until(con):
        notes.append("No stats pass yet. On the SportyBet tab, open any match and click CodeMatch there. It opens the stats by itself.")
    job = {"id": secrets.token_hex(6), "label": "Stats for the upcoming games", "requests": add[:300],
           "created": int(time.time()), "status": "waiting", "received": 0, "failed": 0, "msgs": [],
           "sr_queued": [r["url"] for r in add[:300]], "stats_job": True}
    _start(con, job)
    return jsonify(id=job["id"], n=len(job["requests"]), notes=notes)


@bp.post("/calendar")
def queue_calendar():
    """Every upcoming game of one sport. The first page says how many there are; the others follow in the same trip."""
    _from_app()
    from .. import fixtures
    con = get_db()
    bb = request.form.get("sport") == "bb"
    sid = "sr:sport:2" if bb else "sr:sport:1"
    job = make_job(con, f"the {fixtures.SPORT_NAME[sid]} calendar", [fixtures.request(sid, 1)], follow="calendar")
    job.update(calendar=sid, league_import=True, redirect_to=url_for("simple.today_page", sport="bb" if bb else "fb", step=2))
    page = _stats_page(con, "bb" if bb else "fb")           # a match page, so this one click also gets the pass for the stats fetched next
    job["want_pass"] = bool(page)
    _save(con, job)
    return jsonify(id=job["id"], n=1, url=page, need_pass=bool(page), notes=[])


def _follow_calendar(con, j, text):
    """The first page of the calendar is in: ask for the pages after it."""
    from .. import fixtures
    try:
        obj = json.loads(text, strict=False)
    except ValueError:
        return []
    if not fixtures.is_calendar(obj):
        return []
    sid = j.get("calendar") or next(((e.get("sport") or {}).get("id") for t in obj["data"]["tournaments"] for e in t.get("events") or []), None)
    if not sid or sid in (j.get("followed") or []):
        return []
    j["followed"] = [*(j.get("followed") or []), sid]
    add = [fixtures.request(sid, p) for p in fixtures.begin(con, sid, int(obj["data"]["totalNum"] or 0), j["created"])]
    j["requests"] += add
    return add


MAX_GAMES = 200           # games one league fetch takes; the rest come with the next press


def usual_span(con, sport):
    """The days of the last fetch, as long as they are not over. After that: as many days again, from today. Leagues are never kept: new
    tournaments start all the time, so the list is fetched again and ticked again."""
    import datetime
    got, today = (store.settings(con).get("last_days") or {}).get(sport) or {}, datetime.datetime.now(datetime.timezone.utc).date()
    try:
        first, last = datetime.date.fromisoformat(got["from"]), datetime.date.fromisoformat(got["to"])
    except (KeyError, TypeError, ValueError):
        return today, today + datetime.timedelta(days=2)
    if last >= today:
        return max(first, today), last
    return today, today + datetime.timedelta(days=min(max((last - first).days, 0), 30))


def _remember_days(con, sport, first, last):
    kept = dict(store.settings(con).get("last_days") or {})
    kept[sport] = {"from": first.isoformat(), "to": last.isoformat()}
    store.save_settings(con, last_days=kept)


def _days_asked():
    """(first day, last day, None) from the form, or (None, None, what is wrong)."""
    from .. import dates
    first, last = dates.day(request.form.get("from")), dates.day(request.form.get("to"))
    if not first or not last:
        return None, None, "Write the dates like 27/12/2026."
    if last < first:
        return None, None, "The first date is after the last one."
    return first, last, None


def _stats_page(con, sport, rows=()):
    """The match page to open when there is no stats pass: of these games, or else of any coming one, the one with the most markets."""
    from .. import fixtures
    from ..sources.sportybet.parse import match_url
    if stats_pass_until(con):
        return None
    bb = sport == "bb"
    rows = list(rows) or [dict(r) for r in con.execute(
        "SELECT event_id, tournament_id, home, away, category, tournament, start_ms, sport_id FROM fixtures WHERE sport_id=? AND simulated=0 AND start_ms>? "
        "ORDER BY n_total DESC LIMIT 1", ("sr:sport:2" if bb else "sr:sport:1", int(time.time() * 1000)))]
    if not rows:
        return None
    return match_url({"sport": {"name": "Basketball" if bb else "Football"}}, max(rows, key=lambda r: fixtures.listed_total(con, r["event_id"])))


def _games_stage(con, job, sport, tids, first, last):
    """Turn this job into the fetch of every game of these leagues on these days: all markets of each, a price check as each one arrives, then stats
    for the fair ones. Returns (its requests, games left for a next press). No requests means the leagues do not play then."""
    from .. import dates, fixtures
    from ..sources.sportybet import snippets
    start, end = dates.window(first, last)
    rows = fixtures.in_leagues(con, "sr:sport:2" if sport == "bb" else "sr:sport:1", tids, start, end)
    left, rows = max(0, len(rows) - MAX_GAMES), rows[:MAX_GAMES]
    n = len(rows)
    if not n:
        return [], 0
    reqs = list(snippets.events_snippet([(r["event_id"], f"{r['home']} v {r['away']}") for r in rows]).requests)
    job.update(label=f"{n} game{'s' if n != 1 else ''} from {len(tids)} league{'s' if len(tids) != 1 else ''}", n_markets=n, price_first=True, fair=0, dear=0,
               received=0, ticked=True, sport=sport, span=[start, end], redirect_to=url_for("simple.today_page", sport=sport, step=3, date=dates.key(first, last)))
    job.setdefault("sr_queued", [])
    return reqs, left


def _new_job(label, requests_):
    return {"id": secrets.token_hex(6), "label": label, "requests": requests_, "created": int(time.time()), "status": "waiting", "received": 0, "failed": 0, "msgs": []}


def _more_note(left):
    return [f"This fetch takes the first {MAX_GAMES} games by kick-off. Press the button again after it for the other {left}."] if left else []


SOON_GAMES = 40           # games of one "Next 3 hours" fetch: about 8 minutes for the AI


def _fetch_soon(con, sport):
    """The games that start in the next hours in leagues with a good price, or with a fair one when there is none."""
    from .. import fixtures
    sid, now = "sr:sport:2" if sport == "bb" else "sr:sport:1", int(time.time())
    start, end = now * 1000 + fixtures.SOON_GAP, (now + fixtures.SOON_H * 3600) * 1000
    cuts, rows = fixtures.prices(con, sid, now * 1000), []
    for word in ("good", "fair"):
        rows = rows or fixtures.in_leagues(con, sid, [t for t, c in cuts.items() if fixtures.price_word(c) == word], start, end)
    if not rows:
        return jsonify(error=f"No game in a league with a good or fair price starts in the next {fixtures.SOON_H} hours. Choose days and leagues instead."), 400
    from ..sources.sportybet import snippets
    left, rows = max(0, len(rows) - SOON_GAMES), rows[:SOON_GAMES]
    n, page = len(rows), _stats_page(con, sport, rows)
    job = _new_job(f"{n} game{'s' if n != 1 else ''} of the next {fixtures.SOON_H} hours", list(snippets.events_snippet([(r["event_id"], f"{r['home']} v {r['away']}") for r in rows]).requests))
    job.update(n_markets=n, price_first=True, fair=0, dear=0, ticked=True, sport=sport, span=[start, end], sr_queued=[],
               redirect_to=url_for("simple.today_page", sport=sport, step=3, soon=now))
    _start(con, job)
    return jsonify(id=job["id"], n=n, url=page, need_pass=not stats_pass_until(con), notes=[f"The first {SOON_GAMES} to start are fetched, {left} others are not."] if left else [])


DAY_GAMES = 60            # games of one Rollover day, both sports together


@bp.post("/rollover-day")
def rollover_day():
    """One press for a day of a Rollover plan: the newest list of football and basketball games, then every bet of the best priced ones of that day."""
    _from_app()
    from .. import fixtures
    from ..analysis import rollover as plan_
    from .rollover import _window
    con = get_db()
    p = plan_.now(plan_.load(con), request.args.get("plan"))
    if not p or p["state"] != "ready":
        return jsonify(error="This plan is not waiting for a new day. Reload the page."), 400
    start, end = _window(p)
    job = _new_job(f"Fixtures of day {len(p['steps']) + 1}", [fixtures.request(s, 1) for s in ("sr:sport:1", "sr:sport:2")])
    page = _stats_page(con, "fb")
    job.update(follow="calendar", next="day", day=[start, end], n_lists=0, ticked=True, sport="fb", want_pass=bool(page), sr_queued=[],
               redirect_to=url_for("rollover.index", plan=p["id"]))
    _start(con, job)
    return jsonify(id=job["id"], n=len(job["requests"]), url=page, need_pass=bool(page), notes=[])


PAGE_GAMES = {"build": 100, "markets": 60, "picks": 60}            # the Parlay Builder asks the AI about the picks of a slip only, so it can look at more games


@bp.post("/best-games")
def best_games():
    """One press on any page: the newest list of football, basketball or both, then every bet of the games in the best priced leagues. Nobody ticks a league (Eddie, 2 Jan 2027)."""
    _from_app()
    from .. import dates, fixtures
    con, page_ = get_db(), request.form.get("page")
    first, last, wrong = _days_asked()
    if wrong:
        return jsonify(error=wrong), 400
    if page_ not in PAGE_GAMES:
        return jsonify(error="Reload the page and try again."), 400
    sport = request.form.get("which") if request.form.get("which") in ("fb", "bb") else "both"
    sids = [s for s, k in (("sr:sport:1", "fb"), ("sr:sport:2", "bb")) if sport in (k, "both")]
    job = _new_job("the best games", [fixtures.request(s, 1) for s in sids])
    own = "bb" if sport == "bb" else "fb"
    page = _stats_page(con, own)
    shown = own if sport != "both" else "bb" if request.form.get("sport") == "bb" else "fb"            # a page of one sport opens on that one
    days = {"from": f"{first:%d/%m/%Y}", "to": f"{last:%d/%m/%Y}"}
    to = (url_for("simple.build", sport=sport, odds=request.form.get("odds") or None, **days) if page_ == "build"
          else url_for("simple.markets_page", sport=shown) if page_ == "markets" else url_for("simple.today_page", sport=shown, step=3))
    for k in ("fb", "bb"):
        if sport in (k, "both"):
            _remember_days(con, k, first, last)
    job.update(follow="calendar", next="day", day=list(dates.window(first, last)), sids=sids, most=PAGE_GAMES[page_], none=NO_GAMES, n_lists=0, ticked=True, sport=own, want_pass=bool(page),
               sr_queued=[], redirect_to=to)
    _start(con, job)
    return jsonify(id=job["id"], n=len(job["requests"]), url=page, need_pass=bool(page), notes=[])


NO_GAMES = "No game in a league with a good or fair price is left on these days. Try more days."


def _share(by_sport, most):
    """The best priced games first. With two sports they take turns, so one sport never fills the list while the other has good games."""
    ranked = [(i, r) for rows in by_sport for i, r in enumerate(sorted(rows, key=lambda r: r[:3]))]
    return [r for _, r in sorted(ranked, key=lambda x: (x[0], x[1][0]))[:most]]


def _day_round(con, j):
    """Both lists are in: the games of that day from the leagues with the best price, those with a fair price only to fill up."""
    from .. import fixtures
    from ..sources.sportybet import snippets
    now, by_sport, used = int(time.time() * 1000), [], {}
    start, end = max(j["day"][0], now + fixtures.SOON_GAP), j["day"][1]
    for sid in j.get("sids") or ("sr:sport:1", "sr:sport:2"):
        fixtures.finish(con, sid)
        cuts = fixtures.prices(con, sid, now)
        tids = [t for t, c in cuts.items() if fixtures.price_word(c) in ("good", "fair")]
        by_sport.append([(cuts[r["tournament_id"]], r["start_ms"], r["event_id"], f"{r['home']} v {r['away']}", r) for r in fixtures.in_leagues(con, sid, tids, start, end)])
    rows = _share(by_sport, j.get("most") or DAY_GAMES)
    for price, _, _, _, r in rows:
        x = used.setdefault(r["tournament_id"], {"name": r["tournament"] or "A league", "country": r["category"] or "", "price": round(price, 1), "n": 0, "sport": "bb" if r["sport_id"] == "sr:sport:2" else "fb"})
        x["n"] += 1
    if rows:
        store.save_settings(con, best_leagues={"ts": int(time.time()), "rows": sorted(used.values(), key=lambda x: x["price"])})
    reqs = list(snippets.events_snippet([(r[2], r[3]) for r in rows]).requests) if rows else []

    def go(job):
        job.pop("next", None)
        job.pop("follow", None)
        if reqs:
            job.update(n_markets=len(rows), price_first=True, fair=0, dear=0, span=[start, end])
        else:
            job["nothing"] = True
            job["msgs"].append([False, job.get("none") or NO_DAY])
        job["requests"] = job["requests"] + reqs
        return reqs
    return _update_job(con, j["id"], go)[1] or []


NO_DAY = "No game with a good or fair price is left on that day. Skip the day, or look again later."


@bp.post("/fetch-leagues")
def fetch_leagues():
    """Every game of the ticked leagues on the typed days, in one trip."""
    _from_app()
    from .. import dates, fixtures
    con = get_db()
    sport = "bb" if request.form.get("sport") == "bb" else "fb"
    if request.form.get("soon"):
        return _fetch_soon(con, sport)
    first, last, wrong = _days_asked()
    if wrong:
        return jsonify(error=wrong), 400
    tids = list(dict.fromkeys(t for t in request.form.getlist("tid") if t))
    if not tids:
        return jsonify(error="Tick at least one league first."), 400
    job = _new_job("", [])
    job["requests"], left = _games_stage(con, job, sport, tids, first, last)
    if not job["requests"]:
        return jsonify(error="The ticked leagues have no games left to play on these days."), 400
    _remember_days(con, sport, first, last)
    page = _stats_page(con, sport, fixtures.in_leagues(con, "sr:sport:2" if sport == "bb" else "sr:sport:1", tids, *dates.window(first, last))[:MAX_GAMES])
    _start(con, job)
    return jsonify(id=job["id"], n=job["n_markets"], url=page, need_pass=not stats_pass_until(con), notes=_more_note(left))


def _next_round(con, j):
    """A fetch in two rounds (a booking code) has its first one in. Returns the requests of the second, or [] when there is none."""
    return _code_round(con, j) if j.get("next") == "code" else _slips_round(con, j) if j.get("next") == "slips" else _results_round(con, j) if j.get("next") == "results" else _day_round(con, j) if j.get("next") == "day" else []


def _results_round(con, j):
    """The codes to check are in: now the scores of their games."""
    from . import slips
    reqs = slips.scores_left(con, j)

    def go(job):
        job.pop("next", None)
        job["requests"] = job["requests"] + reqs
        return reqs
    return _update_job(con, j["id"], go)[1] or []


def _slips_round(con, j):
    """The codes are in: keep the number asked for, then fetch the games in them."""
    from . import slips
    reqs, said = slips.chosen(con, j)

    def go(job):
        job.pop("next", None)
        job.update(said=said, n_lists=job.get("received", 0))
        if not said:
            job["nothing"] = True
            job["msgs"].append([False, "SportyBet sent no booking code that fits. Try more days, other total odds, or check the codes you pasted."])
        job["requests"] = job["requests"] + reqs
        return reqs
    return _update_job(con, j["id"], go)[1] or []


# ---------- the odds are checked before a code is made ----------
def make_requests(rows):
    """What asks SportyBet for the codes, from the picks as they stand now: one request for each part. The parts are numbered again from 1."""
    from ..sources.sportybet import snippets
    parts = {}
    for r in rows:
        parts.setdefault(r.get("part") or 1, []).append(r)
    out = []
    for i, p in enumerate(sorted(parts), 1):
        for r in parts[p]:
            r["part"] = i
        out += snippets.make_code_requests([r["sel"] for r in parts[p]], (i, len(parts)))
    return out


SWAP_CHANCE = 0.10        # a bet that takes the place of a ticked one wins at most this much less often


def _next_best(con, r, taken, least=0.0):
    """The bet that takes the place of a pick whose odds moved a lot or that is gone: the AI chooses it from the game's best priced bets, as on the page.
    Returns (candidate or None, why there is none or None, reviewed)."""
    from ..analysis import bet_types, choice, llm, ranking, review
    from . import simple
    eid = r["sel"]["eventId"]
    if eid in taken:
        return None, "another pick of this game is already in the code", True
    ev = con.execute("SELECT start_ms, sport_id FROM events WHERE event_id=?", (eid,)).fetchone()
    if not ev or not ev["start_ms"]:
        return None, "the game is not saved here", True
    sport = "bb" if ev["sport_id"] == "sr:sport:2" else "fb"
    f = {**choice.DEFAULTS, **choice.MARKET_DEFAULTS, "own": True}
    mine = bet_types.of_market(con, eid, r["sel"]["marketId"])
    rows = ranking.games(con, sport, ev["start_ms"], ev["start_ms"] + 1, types=True)
    if (r["odds"] or 9) < f["lo"]:                                # a slip of picks that win 9 times in 10 pays less for each
        f["lo"] = 1.02
    floor = max(least, (r["prob"] or 0) - SWAP_CHANCE)                       # never a clearly riskier bet than the one that was ticked
    rows = [(g, [c for c in cands if c["prob"] >= floor]) for g, cands in rows if g["event_id"] == eid]
    rows = [(g, [c for c in cands if c["type"] == mine] or cands) for g, cands in rows]        # the same type of bet when there is one
    plan, _ = ranking.plan(rows, "cost", {**f, "goal": None, "show": 1})
    if not plan:
        return None, "this game has no other bet that is about as likely to win", True
    g, opts = plan[0]
    if not llm.active(con):
        return opts[0], None, False
    v = review.complete(con, [simple._facts(con, g, opts, sport == "bb")], "cost")[0].get(eid)
    if not v:
        return (None, "the AI could not check another bet of this game just now", True) if llm.config(con)["strict"] else (opts[0], None, False)
    if v["choice"] is None:
        return None, f"the AI left the game out: {v['reason']}", True
    return opts[v["choice"]], None, True


def _code_round(con, j):
    """The games of a code were fetched again. A pick whose odds hardly moved stays. One that moved a lot, or is gone, gives way to the game's next best
    bet; when there is none it is left out. Then the code is asked for, from what stands now."""
    from ..analysis import gate, supervisor
    rows, fetched = [dict(r) for r in j["check"]], set(j.get("fetched", []))
    now = store.find_picks(con, [r["sel"] for r in rows])
    playing = {id(s) for s in gate.filter_ticked(con, [r["sel"] for r in rows])[0]}
    calm, moved, dropped = [], [], []
    for r, n in zip(rows, now):
        what = r["label"] or "a pick"
        if id(r["sel"]) not in playing:
            dropped.append({"match": r["match"], "label": what, "why": "the game has started"})
        elif r["sel"]["eventId"] not in fetched:
            calm.append(r)                                       # could not be looked at: SportyBet itself refuses it if it is gone
        elif n is None:
            moved.append((r, "it is no longer on offer"))
        elif r["odds"] and abs(n["odds"] / r["odds"] - 1) > supervisor.APPROVED_MOVE:
            moved.append((r, f"its odds went from {r['odds']:.2f} to {n['odds']:.2f}"))
        else:
            calm.append(r)
    taken = {r["sel"]["eventId"] for r in calm}
    for r, why in moved:
        c, no, seen = _next_best(con, r, taken, 0.9 if j.get("rollover") and (r["prob"] or 0) >= 0.9 else 0.8 if (r["prob"] or 0) >= 0.8 else 0.0)      # a pick that wins 8 in 10 never gives way to one that wins less
        if not c:
            dropped.append({"match": r["match"], "label": r["label"] or "a pick", "why": f"{why}, and {no}"})
            continue
        taken.add(c["event_id"])
        same = all(str(c["sel"].get(k) or "") == str(r["sel"].get(k) or "") for k in ("marketId", "specifier", "outcomeId"))
        r["swap"] = {"from": r["label"] or "a pick", "why": why, "same": same, "seen": seen}
        r.update(sel=c["sel"], label=c["label"], odds=c["odds"], prob=c["prob"])
        calm.append(r)
    order = {id(r): i for i, r in enumerate(rows)}
    calm.sort(key=lambda r: order[id(r)])
    reqs = make_requests(calm)

    def go(job):
        job.pop("next", None)
        job.update(check=calm, dropped=dropped, n_make=len(reqs) or 1)
        job["requests"] = job["requests"] + reqs
        if not reqs:
            job["msgs"].append([False, "No pick is left, so no code was asked for."])
        return reqs
    return _update_job(con, j["id"], go)[1] or []


FOLLOW_DAYS = 7           # a league list holds games weeks ahead; only those this near are fetched in full with it


def whole_games(con, job, tids=()):
    """A fetch of league lists that goes on to every market of their games, the price check and the stats, like the ticks on Value Singles.
    Returns what the page needs to know: {need_pass, url}, the url being a match page where the button can open the stats."""
    job.update(league_games=True, price_first=True, fair=0, dear=0, ticked=True, league_import=False)
    job.setdefault("sr_queued", [])
    job.setdefault("redirect_to", url_for("simple.today_page", step=3))
    job.setdefault("sport", "bb" if "sport=bb" in job["redirect_to"] else "fb")
    _save(con, job)
    if stats_pass_until(con):
        return {"need_pass": False, "url": None}
    from ..sources.sportybet.parse import match_url
    now, tids = int(time.time() * 1000), list(tids)
    rows = [dict(r) for t in ("events", "fixtures") for r in con.execute(
        f"SELECT event_id, tournament_id, home, away, category, tournament, start_ms, sport_id, {'n_markets' if t == 'events' else 'n_total'} AS n FROM {t} "
        "WHERE start_ms>? AND event_id LIKE 'sr:match:%'", (now,))]
    if not rows:
        return {"need_pass": True, "url": None}
    best = max(rows, key=lambda r: (r["tournament_id"] in tids, r["n"] or 0))
    return {"need_pass": True, "url": match_url({"sport": {"name": "Basketball" if best["sport_id"] == "sr:sport:2" else "Football"}}, best)}


def _follow_leagues(j, text):
    """A league list arrived: its games of the coming days, each to be fetched in full on the same trip."""
    from ..sources.sportybet import snippets
    from ..sources.sportybet.parse import classify
    try:
        obj = json.loads(text, strict=False)
    except ValueError:
        return []
    if classify(obj) != "league":
        return []
    now, had = int(time.time() * 1000), j.setdefault("games", [])
    seen, todo = set(had), []
    for lg in obj["data"]:
        for e in (lg.get("events") or []) if isinstance(lg, dict) else []:
            eid, at = str(e.get("eventId") or ""), e.get("estimateStartTime") or 0
            if eid.startswith("sr:match:") and eid not in seen and now < at < now + FOLLOW_DAYS * 86400000:
                seen.add(eid)
                todo.append((at, eid, f"{e.get('homeTeamName')} v {e.get('awayTeamName')}"))
    todo = sorted(todo)[:max(0, MAX_GAMES - len(had))]
    if not todo:
        return []
    had += [eid for _, eid, _ in todo]
    add = list(snippets.events_snippet([(eid, name) for _, eid, name in todo]).requests)
    j["requests"] += add
    return add


def _price_first(con, job_id, text):
    """A game of a league fetch arrived: is anything in it priced fairly? Returns (fair, the stats to ask for), or None when it is something else."""
    j = _job(con)
    if not j or j["id"] != job_id or not j.get("price_first"):
        return None
    from ..analysis import price
    try:
        ev = (json.loads(text, strict=False) or {}).get("data")
    except (ValueError, AttributeError):
        return None
    if not isinstance(ev, dict) or not ev.get("eventId") or "markets" not in ev:
        return None
    mid = str(ev["eventId"]).split(":")[-1]
    if not mid.isdigit():
        return None
    fair, best = price.worth_a_look(ev)
    if not fair and not j.get("day"):                            # a Rollover day is small and uses bets at low odds: the AI gets the stats of every game of it
        con.execute("DELETE FROM blobs WHERE key=?", (f"fair:{mid}",))
        con.commit()
        return False, []                                    # it is ranked by its odds like any other game; only the stats are not asked for
    con.execute("DELETE FROM blobs WHERE key=?", (f"sr_none:{mid}",))
    if fair:
        price.save_fair(con, mid, best)
    store.put_blob(con, f"sr_asked:{mid}", "meta", {"ts": int(time.time())})
    add, already, known = [], set(j.get("sr_queued") or []), store.get_blob(con, f"sr_match:{mid}")
    if known and isinstance(known[0], dict) and known[0].get("home"):
        _queue_from_teams(con, known[0], int(time.time()), already, add)          # both teams are known: only what is missing or a day old
    else:
        _q_sr(add, already, f"match info: {ev.get('homeTeamName')} v {ev.get('awayTeamName')}", f"{GISMO_BASE}/match_info/{mid}")
    return True, _worth_asking(con, mid, add)


def _worth_asking(con, mid, add):
    """All the stats for a game the system itself can pick from; only the ones that decide a pick for a game that needs a market chosen (cost 3 to 5)."""
    from ..analysis import price
    fair = price.fair_games(con).get(str(mid))
    if fair and fair["cost"] > price.SYSTEM_LIMIT:
        return [q for q in add if q["url"].split("/gismo/")[-1].split("/")[0] in CORE_STATS]
    return add


@bp.post("/stats-games")
def stats_games():
    """Stats for the games the person ticked. Each game starts with its match, whose answer names both teams and the
    season; the rest of the stats are then asked for from those ids (see _sr_add_for_event)."""
    _from_app()
    con = get_db()
    eids = [e for e in dict.fromkeys(request.form.getlist("eid")) if e.startswith("sr:match:")][:MAX_TICKED_STATS]
    if not eids:
        return jsonify(error="Tick at least one game first."), 400
    add, already = [], set()
    for e in eids:
        row = con.execute("SELECT home, away FROM events WHERE event_id=?", (e,)).fetchone()
        mid = e.split(":")[-1]
        if not row or not mid.isdigit():
            continue
        _q_sr(add, already, f"match stats: {row['home']} v {row['away']}", f"{GISMO_BASE}/stats_match_stats/{mid}")
        store.put_blob(con, f"sr_asked:{mid}", "meta", {"ts": int(time.time())})
        con.execute("DELETE FROM blobs WHERE key=?", (f"sr_none:{mid}",))
    con.commit()
    if not add:
        return jsonify(error="Those games are not saved. Fetch the league games first."), 400
    need_pass = not stats_pass_until(con)
    # the match page of a ticked game: its Statistics tab gives the pass, so one click there gets everything
    rows = [r for r in (con.execute("SELECT event_id, home, away, category, tournament, start_ms, sport_id FROM events "
                                    "WHERE event_id=?", (e,)).fetchone() for e in eids) if r]
    from ..sources.sportybet.parse import match_url
    first = min(rows, key=lambda r: r["start_ms"] or 0)
    bb = first["sport_id"] == "sr:sport:2"
    page = match_url({"sport": {"name": "Basketball" if bb else "Football"}}, dict(first)) if need_pass else None
    back = url_for("rollover.index", plan=request.form["plan"]) if request.form.get("plan", "").isdigit() else url_for("simple.today_page", **({"sport": "bb"} if bb else {}))
    job = {"id": secrets.token_hex(6), "label": f"Stats for {len(add)} ticked game{'s' if len(add) != 1 else ''}",
           "requests": add, "created": int(time.time()), "status": "waiting", "received": 0, "failed": 0, "msgs": [],
           "sr_queued": [r["url"] for r in add], "stats_job": True, "redirect_to": back}
    _start(con, job)
    return jsonify(id=job["id"], n=len(add), url=page, need_pass=need_pass, notes=[])


@bp.post("/queue")
def queue():
    _from_app()
    body = request.get_json(silent=True) or {}
    job = make_job(get_db(), body.get("label"), body.get("requests"))
    if not job:
        return jsonify(error="nothing to fetch"), 400
    return jsonify(id=job["id"], n=len(job["requests"]))


def _token_exp(token: str) -> int | None:
    """Extract unix expiry timestamp from Sportradar token `exp=12345~hmac=...`, if present."""
    m = re.search(r"(?:^|~)exp=(\d+)", token or "")
    return int(m.group(1)) if m else None


SR_BASE = re.compile(r"^https://(?:lmt|widgets)\.fn\.sportradar\.com/[\w/:.+%-]{1,80}$")


def _save_sr_token(con, token: str, base: str = ""):
    """Keep the stats pass, when it runs out and the address it came from: a pass is only known to work there."""
    token = (token or "").strip()
    if not token:
        return
    now = int(time.time())
    exp = _token_exp(token)
    if exp is not None and exp <= now + 15:
        return
    base = base.strip().rstrip("/")
    if not SR_BASE.match(base):
        old = store.get_blob(con, "sr_token")
        base = (old[0].get("base") or "") if old and isinstance(old[0], dict) and old[0].get("token") == token else ""
    store.put_blob(con, "sr_token", "meta", {"token": token, "exp": exp, "ts": now, "base": base})


def _get_sr_token(con) -> str:
    row = store.get_blob(con, "sr_token")
    if not row or not isinstance(row[0], dict):
        return ""
    data = row[0]
    token = (data.get("token") or "").strip()
    if not token:
        return ""
    now = int(time.time())
    exp = data.get("exp")
    if exp is not None:
        return token if int(exp) > now + 30 else ""
    ts = int(data.get("ts") or 0)
    return token if (now - ts) < 540 else ""


def _sr_base(con) -> str:
    """The address the saved pass came from, for the button to send every stats request to."""
    row = store.get_blob(con, "sr_token")
    return (row[0].get("base") or "") if row and isinstance(row[0], dict) else ""


def _stats_catch_up_job(con):
    """A job for the stats a finished fetch could not get (no stats pass then). Used once, when a pass shows up."""
    row = store.get_blob(con, "sr_pending")
    if not row or not isinstance(row[0], dict):
        return None
    saved = [u for u in (row[0].get("urls") or []) if isinstance(u, str) and u.startswith(GISMO_BASE)]
    store.put_blob(con, "sr_pending", "meta", {"urls": []})
    if not saved or time.time() - int(row[0].get("ts") or 0) > 12 * 3600:
        return None
    # Only the match requests of games that are still to be played, and no more than one ticked fetch holds. Each
    # match answer brings its own team, table and lineup requests, so older leftovers must not be replayed whole.
    now = int(time.time() * 1000)
    matches, others = [], []
    for u in saved:
        m = re.search(r"/(?:stats_match_stats|match_info)/(\d+)$", u)
        if not m:
            if u not in others:
                others.append(u)                  # a team or table request: it brings no further requests
            continue
        ev = con.execute("SELECT start_ms FROM events WHERE event_id=?", (f"sr:match:{m.group(1)}",)).fetchone()
        if ev and (ev["start_ms"] or 0) > now and u not in matches:
            matches.append(u)
    matches = matches[:MAX_GAMES]
    urls = matches + others[:300 - len(matches)]
    if not urls:
        return None
    job = {"id": secrets.token_hex(6), "label": ("Stats left over from the last fetch" if not matches else f"Stats for {len(matches)} games left over from the last fetch"),
           "requests": [{"label": "stats", "url": u, "sr_gismo": True} for u in urls],
           "created": int(time.time()), "status": "fetching", "received": 0, "failed": 0, "msgs": [],
           "sr_queued": list(urls), "stats_job": True, "after": row[0].get("job"), "redirect_to": row[0].get("redirect_to")}
    if not job["redirect_to"]:
        job.pop("redirect_to")
    _save(con, job)
    return job


def stats_pass_until(con):
    """When the saved stats pass runs out (epoch seconds), or 0 when there is none to use."""
    if not _get_sr_token(con):
        return 0
    row = store.get_blob(con, "sr_token")
    d = row[0] if row and isinstance(row[0], dict) else {}
    if d.get("exp"):
        return int(d["exp"])
    return int(d.get("ts") or 0) + 540


@bp.get("/job")
def job():
    con = get_db()
    _from_button(con)
    from ..sources.sportybet.snippets import BUTTON_VERSION
    outdated = request.args.get("v") != BUTTON_VERSION
    if outdated != bool(store.settings(con).get("button_outdated")):
        store.save_settings(con, button_outdated=outdated)
    srt = (request.args.get("srt") or "").strip()
    if srt:
        _save_sr_token(con, srt, request.args.get("srb") or "")
    sr_token = srt or _get_sr_token(con)
    base = _sr_base(con)
    j = _job(con)
    if (not j or j["status"] != "waiting" or time.time() - j["created"] > 3600) and sr_token:
        j = _stats_catch_up_job(con)            # stats that were skipped for lack of a pass, now that there is one
        if j:
            return jsonify(id=j["id"], requests=j["requests"], sr_token=sr_token, sr_base=base,
                       want_stats=bool(j.get("price_first") or j.get("sr_queued")))
    if not j or j["status"] != "waiting" or time.time() - j["created"] > 3600:
        return jsonify(requests=[], sr_token=sr_token, sr_base=base,
                       message="nothing queued. In CodeMatch, press a \"Fetch with the CodeMatch "
                               "button\" button first, or open a match page here and click again.")
    if outdated and j.get("next") in ("slips", "results", "day"):
        return jsonify(requests=[], sr_token=sr_token, sr_base=base, message="this bookmark is an old one. In CodeMatch, open Settings, drag the new "
                       "button to your bookmarks bar, delete this one, then click the new one here.")
    return jsonify(sr_token=sr_token, sr_base=base, **(_hand_out(con, outdated) or {"requests": []}))


def _hand_out(con, outdated=False):
    """Give the waiting fetch to the button that asked, once. An old bookmark knows no second round, so it gets the code request with the games."""
    with _JOB_LOCK:
        con.execute("BEGIN IMMEDIATE")
        try:
            j = _job(con)
            if not j or j["status"] != "waiting" or time.time() - j["created"] > 3600:
                con.rollback()
                return None
            j["status"] = "fetching"
            if outdated:
                j["old_button"] = True
                if j.pop("next", None) == "code":
                    j["requests"] = j["requests"] + make_requests(j["check"])
            _save(con, j)
        except Exception:
            con.rollback()
            raise
    return {"id": j["id"], "requests": j["requests"], "want_stats": bool(j.get("price_first") or j.get("sr_queued") or j.get("want_pass"))}


WAIT_S = 10               # how long one question from the waiting button is held open: Chrome slows timers in a hidden tab, not answers
HEARD_S = 25              # a button not heard from for this long is gone


@bp.get("/wait")
def wait():
    """The button stays on the SportyBet tab after a fetch and asks here for the next one, so one click serves the whole session."""
    con = get_db()
    _from_button(con)
    srt = (request.args.get("srt") or "").strip()
    if srt:
        _save_sr_token(con, srt, request.args.get("srb") or "")
    store.put_blob(con, "button_heard", "meta", {"ts": time.time(), "match": request.args.get("m") == "1"})
    con.commit()
    end = time.time() + (0 if current_app.config.get("TESTING") else WAIT_S)
    while True:
        j = _job(con)
        if j and j["status"] == "waiting" and time.time() - _OFFERED.get(j["id"], 0) > OFFER_S and time.time() - j["created"] < 3600:
            _OFFERED.clear()
            _OFFERED[j["id"]] = time.time()
            return jsonify(offer=j["id"])        # only offered: a tab that was just closed can't take a fetch with it
        if time.time() >= end:
            return jsonify(requests=[])
        time.sleep(0.4)


OFFER_S = 5
_OFFERED = {}


@bp.post("/take")
def take():
    """The waiting button says it is still there and takes the fetch it was offered."""
    con = get_db()
    _from_button(con)
    j = _job(con)
    got = _hand_out(con) if j and j["id"] == request.args.get("job") else None
    return jsonify(sr_token=_get_sr_token(con), sr_base=_sr_base(con), **(got or {"requests": []}))


def listening(con, j=None):
    """True when a button is waiting on an open SportyBet tab and can do this fetch. For stats it needs a pass, or to be on a match page to get one."""
    got = store.get_blob(con, "button_heard")
    if not got or time.time() - (got[0].get("ts") or 0) > HEARD_S:
        return False
    wants = bool(j and (j.get("price_first") or j.get("stats_job")))
    return bool(not wants or got[0].get("match") or stats_pass_until(con))


def _current_or_adhoc(con, job_id):
    j = _job(con)
    if j and job_id and j["id"] == job_id:
        return j
    if j and j["id"] == "adhoc" and j["status"] == "fetching":
        return j
    # the button fetched the match page it was clicked on, with nothing queued
    j = {"id": "adhoc", "label": "a match page", "requests": [], "created": int(time.time()), "status": "fetching",
         "received": 0, "failed": 0, "msgs": []}
    _save(con, j)
    return j


def _made_or_why(j, text, msgs):
    """In a make-a-code trip: note which games arrived (for the odds check), and recognise SportyBet's answer to
    the make request, whether it holds just the new code or the whole code with its picks. Anything else it answers
    is kept (the start of it), so the page can show what SportyBet said."""
    try:
        obj = json.loads(text, strict=False)
    except ValueError:
        obj = None
    data = obj.get("data") if isinstance(obj, dict) else None
    if isinstance(data, dict) and data.get("eventId"):
        j.setdefault("fetched", []).append(data["eventId"])
        return []
    code = (data.get("shareCode") or data.get("code")) if isinstance(data, dict) else None
    if isinstance(obj, dict) and obj.get("bizCode") in (None, 10000) and isinstance(code, str) and code.strip():
        code = code.strip().upper()
        from ..db import get_db
        store.mark_made(get_db(), code)          # made by CodeMatch, so the Audit and Code Surgeon skip it
        link = str(data.get("shareURL") or "")
        if re.match(r"https?://([a-z0-9-]+\.)*sportybet\.com/", link):
            j.setdefault("links", {})[code] = link
        if any(ok and m.startswith(f"Booking code {code} made") for ok, m in j["msgs"] + [list(x) for x in msgs]):
            return []
        return [(True, f"Booking code {code} made on SportyBet. It's checked before it's made, so it's tracked under My results, not audited again.")]
    if any(not ok for ok, _ in msgs):
        return []                            # the importer already said what went wrong
    answer = " ".join(text.split())[:300]
    return [(False, f"SportyBet's answer wasn't a booking code: {answer}" if answer else
                    "SportyBet answered with nothing.")]


GISMO_BASE = "https://lmt.fn.sportradar.com/common/en/Etc:UTC/gismo"
_SR_STALE_SECS = 86400   # re-fetch team form if older than 24 h
_SR_LIVE_STALE_SECS = 60 # re-fetch live telemetry if older than 60 s
_SR_LEAGUE_CAP = 40      # max upcoming games per league response to auto-queue stats for


def _q_sr(add: list[dict], already: set[str], label: str, url: str):
    if url not in already:
        already.add(url)
        add.append({"label": label, "url": url, "sr_gismo": True})


def _sr_queue_football_extras(con, mid_num: str | None, sid, sides, sport_id, now: int, already: set[str], add: list[dict], start_ms: int | None = None, covers: dict | None = None):
    """Queue season stats, team discipline/scoring, usual lineups, match info/funfacts, and live/confirmed squads."""
    covers = covers or {}
    if int(sport_id or 1) not in (1, 2):
        return
    if sid:                                         # every result of the season, once a league: what team strength is worked out from
        el_row = con.execute("SELECT fetched_at FROM season_strength WHERE season_id=? LIMIT 1", (str(sid),)).fetchone()
        if not el_row or now - (el_row[0] or 0) >= _SR_STALE_SECS:
            _q_sr(add, already, f"results: season {sid}", f"{GISMO_BASE}/stats_season_fixtures/{sid}")
    if sid and int(sport_id or 1) == 2:             # basketball: points scored and allowed, which its table lacks
        row = con.execute("SELECT fetched_at FROM season_team_stats WHERE season_id=? LIMIT 1", (str(sid),)).fetchone()
        if not row or now - (row[0] or 0) >= _SR_STALE_SECS:
            _q_sr(add, already, f"season stats: {sid}", f"{GISMO_BASE}/stats_season_uniqueteamstats/{sid}")
    if int(sport_id or 1) != 1:
        return
    if sid:
        sid_s = str(sid)
        row = con.execute("SELECT fetched_at FROM season_team_stats WHERE season_id=? LIMIT 1", (sid_s,)).fetchone()
        if not row or now - (row[0] or 0) >= _SR_STALE_SECS:
            _q_sr(add, already, f"season stats: {sid_s}", f"{GISMO_BASE}/stats_season_uniqueteamstats/{sid_s}")
        ou_row = con.execute("SELECT fetched_at FROM season_overunder_cache WHERE season_id=? LIMIT 1", (sid_s,)).fetchone()
        if covers.get("overunder", True) and (not ou_row or now - (ou_row[0] or 0) >= _SR_STALE_SECS):
            _q_sr(add, already, f"season O/U: {sid_s}", f"{GISMO_BASE}/stats_season_overunder/{sid_s}")
        tg_row = con.execute("SELECT fetched_at FROM season_topscorers WHERE season_id=? LIMIT 1", (sid_s,)).fetchone()
        if covers.get("topgoals", True) and (not tg_row or now - (tg_row[0] or 0) >= _SR_STALE_SECS):
            _q_sr(add, already, f"top scorers: {sid_s}", f"{GISMO_BASE}/stats_season_topgoals/{sid_s}")

        for side in sides:
            tid = side.get("team_id")
            if not tid:
                continue
            tname = side.get("mediumname") or side.get("name") or tid
            lu_row = con.execute(
                "SELECT fetched_at FROM team_lineup_cache WHERE team_id=? AND season_id=? LIMIT 1",
                (tid, sid_s),
            ).fetchone()
            if covers.get("lineups", True) and (not lu_row or now - (lu_row[0] or 0) >= _SR_STALE_SECS):
                _q_sr(add, already, f"lineup: {tname}", f"{GISMO_BASE}/stats_team_usuallineup/{tid}/{sid_s}")
            disc_row = con.execute(
                "SELECT fetched_at FROM team_discipline_scoring WHERE team_id=? AND season_id=? AND kind='discipline' LIMIT 1",
                (tid, sid_s),
            ).fetchone()
            if covers.get("disciplinary", True) and (not disc_row or now - (disc_row[0] or 0) >= _SR_STALE_SECS):
                _q_sr(add, already, f"cards/disc: {tname}", f"{GISMO_BASE}/stats_season_teamdisciplinary/{sid_s}/{tid}")
            sc_row = con.execute(
                "SELECT fetched_at FROM team_discipline_scoring WHERE team_id=? AND season_id=? AND kind='scoring_conceding' LIMIT 1",
                (tid, sid_s),
            ).fetchone()
            if not sc_row or now - (sc_row[0] or 0) >= _SR_STALE_SECS:
                _q_sr(add, already, f"scoring profile: {tname}", f"{GISMO_BASE}/stats_season_teamscoringconceding/{sid_s}/{tid}/-1")

    if mid_num and str(mid_num).isdigit():
        m_int = int(mid_num)
        intel = con.execute(
            "SELECT fetched_at, info_json, funfacts_json, squads_json, live_json, timeline_json, situation_json FROM match_intel_cache WHERE match_id=? LIMIT 1",
            (m_int,),
        ).fetchone()
        fetched_at = (intel["fetched_at"] or 0) if intel else 0
        if not intel or not intel["info_json"] or now - fetched_at >= _SR_STALE_SECS:
            _q_sr(add, already, f"match info: {mid_num}", f"{GISMO_BASE}/match_info/{mid_num}")
        if not intel or not intel["funfacts_json"] or now - fetched_at >= _SR_STALE_SECS:
            _q_sr(add, already, f"fun facts: {mid_num}", f"{GISMO_BASE}/match_funfacts/{mid_num}")

        if start_ms is None:
            ev_r = con.execute("SELECT start_ms FROM events WHERE event_id=? LIMIT 1", (f"sr:match:{mid_num}",)).fetchone()
            start_ms = ev_r["start_ms"] if ev_r else None
        if start_ms:
            now_ms = now * 1000
            near_ko = (now_ms - 10800_000) <= start_ms <= (now_ms + 9000_000)
            is_live = (now_ms - 10800_000) <= start_ms <= now_ms
            if near_ko and (not intel or not intel["squads_json"] or now - fetched_at >= 600):
                _q_sr(add, already, f"confirmed XI: {mid_num}", f"{GISMO_BASE}/match_squads/{mid_num}")
            if is_live and (not intel or not intel["live_json"] or now - fetched_at >= _SR_LIVE_STALE_SECS):
                _q_sr(add, already, f"live stats: {mid_num}", f"{GISMO_BASE}/match_detailsextended/{mid_num}")
                _q_sr(add, already, f"live timeline: {mid_num}", f"{GISMO_BASE}/match_timeline/{mid_num}")
                _q_sr(add, already, f"live momentum: {mid_num}", f"{GISMO_BASE}/stats_match_situation/{mid_num}")


def _sr_queue_cached_match_extras(con, mid_num: str, now: int, already: set[str], add: list[dict], start_ms: int | None = None):
    """If sr_match:<mid_num> metadata is already stored, queue stale/missing H2H, standings, and extras."""
    blob = store.get_blob(con, f"sr_match:{mid_num}")
    if not blob or not isinstance(blob[0], dict):
        return
    meta = blob[0]
    h = meta.get("home") or {}
    a = meta.get("away") or {}
    h_id, a_id = h.get("team_id"), a.get("team_id")
    if h_id and a_id:
        h2h_row = con.execute(
            "SELECT fetched_at FROM h2h_cache WHERE pair_key IN (?, ?) LIMIT 1",
            (f"{h_id}_{a_id}", f"{a_id}_{h_id}"),
        ).fetchone()
        if not h2h_row or now - (h2h_row[0] or 0) >= _SR_STALE_SECS:
            _q_sr(add, already, f"h2h: {h.get('name', h_id)} vs {a.get('name', a_id)}", f"{GISMO_BASE}/stats_team_versusrecent/{h_id}/{a_id}")
    sid = meta.get("season_id")
    if sid:
        st_row = con.execute("SELECT fetched_at FROM league_standings WHERE tournament_id=? LIMIT 1", (str(sid),)).fetchone()
        if not st_row or now - (st_row[0] or 0) >= _SR_STALE_SECS:
            _q_sr(add, already, f"standings: season {sid}", f"{GISMO_BASE}/stats_season_tables/{sid}")
    _sr_queue_football_extras(con, mid_num, sid, (h, a), meta.get("sport_id"), now, already, add, start_ms=start_ms)


def _sr_queue_event_dict(con, data: dict, now: int, already: set[str], add: list[dict]):
    """Queue missing/stale Sportradar form or match_stats for one SportyBet event dict."""
    home = (data.get("homeTeamName") or "").strip()
    away = (data.get("awayTeamName") or "").strip()
    if not home or not away:
        return

    need_match_stats = False
    from ..analysis import features
    ids = features.match_team_ids(con, str(data.get("eventId") or ""))      # by match id when its answer is saved
    for team_name, tid_known in zip((home, away), ids):
        row = features.form_row(con, team_name, tid_known)
        if not row:
            need_match_stats = True
            continue
        team_id = row["team_id"]
        fetched_at = row["fetched_at"] or 0
        if now - fetched_at < _SR_STALE_SECS:
            continue       # fresh enough
        url = f"{GISMO_BASE}/stats_team_lastx/{team_id}"
        if url not in already:
            already.add(url)
            add.append({"label": f"form: {team_name}", "url": url, "sr_gismo": True})

    eid = str(data.get("eventId") or "")
    if eid.startswith("sr:match:"):
        mid_num = eid.split(":")[-1]
        if mid_num.isdigit():
            if need_match_stats:
                url = f"{GISMO_BASE}/stats_match_stats/{mid_num}"
                if url not in already:
                    already.add(url)
                    add.append({"label": f"match stats: {home} v {away}", "url": url, "sr_gismo": True})
            else:
                _sr_queue_cached_match_extras(con, mid_num, now, already, add, start_ms=data.get("estimateStartTime"))


def _queue_from_teams(con, parsed, now, already, add):
    """Both teams and the season are known: queue every stat of theirs that is missing or a day old, less what Sportradar says it has not got."""
    covers = parsed.get("covers") or {}
    for side in (parsed["home"], parsed["away"]):
        tid = side["team_id"]
        row = con.execute("SELECT fetched_at FROM team_form_cache WHERE team_id=? LIMIT 1", (tid,)).fetchone()
        if not row or now - (row[0] or 0) >= _SR_STALE_SECS:
            url = f"{GISMO_BASE}/stats_team_lastx/{tid}"
            if url not in already:
                already.add(url)
                add.append({"label": f"form: {side['mediumname']}", "url": url, "sr_gismo": True})
    h_id, a_id = parsed["home"]["team_id"], parsed["away"]["team_id"]
    h2h_row = con.execute(
        "SELECT fetched_at FROM h2h_cache WHERE pair_key IN (?, ?) LIMIT 1",
        (f"{h_id}_{a_id}", f"{a_id}_{h_id}"),
    ).fetchone()
    if covers.get("headtohead", True) and (not h2h_row or now - (h2h_row[0] or 0) >= _SR_STALE_SECS):
        url = f"{GISMO_BASE}/stats_team_versusrecent/{h_id}/{a_id}"
        if url not in already:
            already.add(url)
            add.append({"label": f"h2h: {parsed['home']['name']} vs {parsed['away']['name']}", "url": url, "sr_gismo": True})
    sid = parsed.get("season_id")
    if sid and covers.get("leaguetable", True):
        st_row = con.execute("SELECT fetched_at FROM league_standings WHERE tournament_id=? LIMIT 1", (str(sid),)).fetchone()
        if not st_row or now - (st_row[0] or 0) >= _SR_STALE_SECS:
            _q_sr(add, already, f"standings: season {sid}", f"{GISMO_BASE}/stats_season_tables/{sid}")
    _sr_queue_football_extras(
        con, parsed.get("match_id"), sid,
        (parsed["home"], parsed["away"]), parsed.get("sport_id"),
        now, already, add, covers=covers,
    )


def _sr_add_for_event(con, text, j):
    """When a SportyBet game, league list, or stats_match_stats response arrives, return Sportradar GISMO
    stats URLs for teams/H2H/standings whose data is missing or stale (> 24 h). Marked sr_gismo=True so the
    bookmarklet can inject the session token automatically. Never returns URLs already queued this trip."""
    try:
        obj = json.loads(text, strict=False)
    except ValueError:
        return []

    already = {r["url"] for r in j.get("requests", [])} | set(j.get("sr_queued", []))
    now = int(time.time())
    add: list[dict] = []

    # Case 1: stats_match_stats arrived -> we now have exact team_ids & season_id!
    from ..sources.sportradar import parser as sr_parser
    if sr_parser.classify(obj) in ("match_stats", "match_info"):
        parsed = sr_parser.parse_match_stats(obj)
        if not parsed:
            return []
        parsed["covers"] = sr_parser.covers(obj)
        _queue_from_teams(con, parsed, now, already, add)
        return _worth_asking(con, parsed.get("match_id"), add)

    # Fixtures come first. Stats are only asked for the games the person ticked (the stats-games route, whose
    # match answers are followed above), so a league or game fetch does not queue stats of its own.
    if not j.get("with_stats"):
        return []

    data = obj.get("data") if isinstance(obj, dict) else None

    # Case 2: SportyBet single event arrived
    if isinstance(data, dict) and "eventId" in data and "markets" in data:
        _sr_queue_event_dict(con, data, now, already, add)
        return add

    # Case 3: SportyBet league list (pcEvents) arrived -> queue stats for upcoming games in the league
    if isinstance(data, list):
        cutoff_ms = (now - 3600) * 1000
        seen_events = 0
        for lg in data:
            if not isinstance(lg, dict) or "events" not in lg:
                continue
            for ev in lg.get("events") or []:
                if not isinstance(ev, dict) or "eventId" not in ev:
                    continue
                est = ev.get("estimateStartTime")
                if est is not None and est < cutoff_ms:
                    continue
                _sr_queue_event_dict(con, ev, now, already, add)
                seen_events += 1
                if seen_events >= _SR_LEAGUE_CAP:
                    return add
        return add

    return []


@bp.post("/import")
def import_one():
    con = get_db()
    _from_button(con)
    job_id = request.args.get("job")
    srt = (request.args.get("srt") or "").strip()
    if srt:
        _save_sr_token(con, srt, request.args.get("srb") or "")
    if request.args.get("badpass"):              # Sportradar refused the saved pass: forget it, so the next page visit gets a new one
        con.execute("DELETE FROM blobs WHERE key='sr_token'")
        con.commit()
        return jsonify(ok=True, add=[])
    if _is_stopped(con, job_id):
        return jsonify(ok=False, stopped=True, add=[])
    refused = request.args.get("refused")
    if refused:
        # SportyBet refused this request; keep its status and the start of its answer, so it can be fixed
        answer = " ".join(request.get_data(as_text=True).split())[:200]
        msg = [False, f"SportyBet refused \"{request.args.get('label', '')[:80]}\" (HTTP {refused[:3]})"
                      + (f": {answer}" if answer else ".")]
        _update_job(con, job_id, lambda j: j["msgs"].append(msg))
        return jsonify(ok=False)
    text = request.get_data(as_text=True)
    msgs = importer.import_text(con, text)
    checked = _price_first(con, job_id, text)

    def apply(j):
        nonlocal msgs
        if j.get("check"):
            generic = "isn't a response type the app uses"
            extra = _made_or_why(j, text, [m for m in msgs if generic not in m[1]])
            if extra:                            # SportyBet's own answer says more than "not a response type"
                msgs = [m for m in msgs if generic not in m[1]] + extra
        add = _follow_hub(con, j, text) if j.get("follow") == "hub_games" else []
        if add:
            j["msgs"].append([True, f"Fetching the {len(add)} games in these codes too, for their full odds"])
        if j.get("follow") == "top_leagues":
            add = _follow_top_leagues(j, text)
        if j.get("follow") == "calendar":
            add = _follow_calendar(con, j, text)
        if j.get("league_games"):
            add = add + _follow_leagues(j, text)
        # Auto-queue missing/stale Sportradar stats for the just-imported game(s)
        sr_add = _sr_add_for_event(con, text, j)
        if checked:
            j["fair" if checked[0] else "dear"] = j.get("fair" if checked[0] else "dear", 0) + 1
            sr_add = checked[1]
        n_games = sum("/stats_match_stats/" in u for u in (j.get("sr_queued") or []))
        if n_games > BIG_FETCH or j.get("fair", 0) > BIG_LEAGUE_FETCH:                    # many games: the stats that decide a pick for all, not every extra for a few
            sr_add = [q for q in sr_add if q["url"].split("/gismo/")[-1].split("/")[0] in CORE_STATS]
        room = MAX_STATS_QUEUE - len(j.get("sr_queued") or [])
        if sr_add and len(sr_add) > max(room, 0):
            sr_add = sr_add[:max(room, 0)]
            if not j.get("queue_capped"):
                j["queue_capped"] = True
                j["msgs"].append([False, f"Stopped adding stats requests at {MAX_STATS_QUEUE} for this fetch. "
                                         "Tick fewer leagues or days at a time."])
        if sr_add:
            queued = j.setdefault("sr_queued", [])
            for item in sr_add:
                if item["url"] not in queued:
                    queued.append(item["url"])
            add = add + sr_add
        is_sr = bool(msgs) and all(m[1].startswith("Sportradar ") for m in msgs)
        if is_sr and all(m[1].startswith("Sportradar had no data") for m in msgs):
            j["sr_empty"] = j.get("sr_empty", 0) + 1       # answered, but there is nothing to save
            msgs = []
        elif is_sr:
            j["sr_received"] = j.get("sr_received", 0) + 1
        else:
            j["received"] += 1
        unused = [m for m in msgs if not m[0] and "isn't a response type the app uses" in m[1]]
        if unused and not j.get("check"):
            j["ignored"] = j.get("ignored", 0) + len(unused)       # pages SportyBet sends along that CodeMatch has no use for
            msgs = [m for m in msgs if m not in unused]
        j["msgs"] += [list(m) for m in msgs]
        return add

    j, add = _update_job(con, job_id, apply)
    if j is None:
        return jsonify(ok=False, stopped=True, add=[])
    return jsonify(ok=all(ok for ok, _ in msgs), add=add, sr_token=_get_sr_token(con), sr_base=_sr_base(con))


@bp.post("/done")
def done():
    con = get_db()
    _from_button(con)
    job_id = request.args.get("job")
    failed = request.args.get("failed")
    if _is_stopped(con, job_id):
        return jsonify(summary=STOPPED)
    now = _job(con)
    if now and now["id"] == job_id:
        add = _next_round(con, now)
        if add:
            return jsonify(add=add, summary="")

    def finish(j):
        try:
            j["failed"] = int(failed or 0)
        except ValueError:
            pass
        j["status"] = "done"
        j["finished"] = int(time.time())

    j, _ = _update_job(con, job_id, finish)
    if j is None:
        return jsonify(summary=STOPPED)
    store.save_settings(con, bridge_used=True)
    for i, code in enumerate(made_codes(j), 1):         # what each code holds, for the results later
        picks = [{k: r.get(k) for k in ("sel", "match", "label", "odds", "prob")} for r in j.get("check") or [] if (r.get("part") or 1) == i]
        store.put_blob(con, f"made_code:{code}", "meta", {"picks": picks, "ts": int(time.time())})
        store.add_my_code(con, code)
    if j.get("rollover") and made_codes(j):
        from .rollover import code_made
        code_made(con, j, made_codes(j)[-1])
    con.commit()
    if j.get("calendar"):
        from .. import fixtures
        fixtures.finish(con, j["calendar"])
        return jsonify(summary=summary(j, con))
    if j and stats_skipped(j):                  # keep them, so one click on a match's Statistics tab gets them all
        store.put_blob(con, "sr_pending", "meta", {"urls": list(j.get("sr_queued") or [])[:MAX_STATS_QUEUE], "ts": int(time.time()),
                                                "job": j["id"], "redirect_to": j.get("redirect_to")})
    if j.get("span") and j.get("price_first"):          # before the AI: the outside price is part of what it reads
        from ..analysis import outside
        try:
            said = outside.fetch(con, j.get("sport") or "fb", *j["span"])
        except Exception:
            current_app.logger.exception("The outside price check failed")
            said = "The outside price check stopped on a fault."
        if said:
            j = _update_job(con, job_id, lambda x: x.update(outside=said))[0] or j
    return jsonify(summary=summary(j))


def made_codes(j):
    """The booking codes SportyBet made in this trip, in the order it made them."""
    out = []
    for ok, m in j["msgs"]:
        if ok and m.startswith("Booking code ") and " made on SportyBet" in m:
            code = m.split()[2]
            if code not in out:
                out.append(code)
    return out


def _league_summary(j):
    """What a league fetch brought, in the order it happens: games, the price check, the stats."""
    fair, dear = j.get("fair", 0), j.get("dear", 0)
    got, asked = fair + dear, j.get("n_markets") or len(j.get("games") or [])
    out = f"{got} game{'s' if got != 1 else ''} in with every market"
    if got < asked:
        out += f", {asked - got} did not arrive"
    if fair + dear:
        out += f". Stats asked for the {fair} best priced" if fair != 1 else ". Stats asked for the best priced one"
    if j.get("sr_received"):
        out += f". {j['sr_received']} stats answers saved"
    if j.get("outside"):
        out += ". " + j["outside"].rstrip(".")
    return out + "." + (" " + (OLD_BUTTON if j.get("old_button") else STATS_SKIPPED) if stats_skipped(j) else "")


OLD_BUTTON = ("Team stats were NOT fetched: the CodeMatch bookmark you clicked is an old one, and only the new one can open the stats. "
              "In Settings, drag the new button to your bookmarks bar, delete the old one, then fetch again.")


def summary(j, con=None):
    if j.get("results"):
        n = sum(ok and "final score" in m for ok, m in j["msgs"])
        return f"{n} score{'s' if n != 1 else ''} in."
    if j.get("day") and j.get("nothing"):
        return j.get("none") or NO_DAY
    if j.get("price_first"):
        return _league_summary(j)
    if j.get("calendar") and con is not None:
        from .. import fixtures
        p = fixtures.progress(con, j["calendar"])
        return f"{p['got']} games listed" + (f", {p['missing']} of SportyBet's {p['total']} did not arrive." if p["missing"] else ".")
    if j.get("said"):
        n = max(0, j.get("received", 0) - j["n_lists"])
        return f"{j['said']}. {n} game{'s' if n != 1 else ''} fetched with every market."
    made = made_codes(j)
    if len(made) == 1:
        return f"Booking code {made[0]} made on SportyBet."
    if made:
        asked = j.get("n_make") or len(made)
        return (f"Booking codes {', '.join(made)} made on SportyBet" +
                (f" ({len(made)} of the {asked} asked for)." if len(made) < asked else "."))
    good = [m for ok, m in j["msgs"] if ok and not m.startswith("Sportradar ")]
    sr_good = [m for ok, m in j["msgs"] if ok and m.startswith("Sportradar ")]
    bad = [m for ok, m in j["msgs"] if not ok]
    if not good and sr_good:
        out = f"imported {len(sr_good)} Sportradar stat{'s' if len(sr_good) != 1 else ''}"
    else:
        out = f"imported {len(good)} item{'s' if len(good) != 1 else ''}"
        if sr_good:
            out += f" (+{len(sr_good)} Sportradar stats)"
    if bad:
        top = max(set(bad), key=bad.count)
        out += f", {len(bad)} couldn't be read (most often: {' '.join(top.split())[:90]})"
    return out + "." + (" " + STATS_SKIPPED if stats_skipped(j) else "")


STATS_SKIPPED = ("Team stats were NOT fetched: SportyBet's stats service needs a fresh pass that only a match page gives. "
                 "Open any match on SportyBet and click the button there: it opens the stats by itself. If it can't, click the small chart icon beside the match name (Stats on the phone site) and click the button again.")


def stats_skipped(j):
    """Stats were lined up but none arrived. The button skips them all when it has no valid stats pass (token)."""
    return (bool(j.get("sr_queued")) and not j.get("sr_received", 0) and not j.get("sr_empty", 0)
            and j.get("status") == "done")


def today_needs(con):
    from ..analysis import today
    return today.needs_stats(con)


@bp.get("/status")
def status():
    _from_app()
    j = _job(get_db())
    want = request.args.get("job")
    if not j or (want and want not in (j["id"], j.get("after"))):
        return jsonify(status="unknown")
    out = dict(
        status=j["status"],
        received=j.get("sr_received", 0) if j.get("stats_job") else j["received"],
        total=j.get("n_markets") or len(j["requests"]),
        sr_received=0 if j.get("stats_job") else j.get("sr_received", 0),
        sr_total=0 if j.get("stats_job") else len(j.get("sr_queued", [])),
        failed=j.get("failed", 0),
        old_button=bool(j.get("old_button")), listening=listening(get_db(), j), nothing=bool(j.get("nothing")),
        msgs=j["msgs"][-40:],
        summary=summary(j, get_db()),
        ticked=bool(j.get("ticked")), picks_url=j.get("redirect_to") if j.get("ticked") and j.get("received") else None,
        empty=bool(j.get("stats_job") and j.get("sr_empty") and not j.get("sr_received")),
        skipped=bool(j.get("stats_job")) and stats_skipped(j),        # the page keeps watching: the next click on a Statistics tab gets them
    )
    if j["status"] == "fetching" and j.get("slips") and "next" not in j and j.get("said") and not j["slips"].get("codes"):
        out["early"] = j["redirect_to"]                              # the codes are in: they can be read while their games still come
    if j["status"] == "done" and j.get("rollover") and made_codes(j):    # the Rollover page shows the code itself, with the slip as it stands now
        out["redirect_to"] = url_for("rollover.index", plan=j["rollover"]["plan"])
    elif j["status"] == "done" and j.get("check") is not None:
        from flask import render_template
        out["check_html"] = render_template("_odds_check.html", c=odds_check(get_db(), j))
    if j["status"] == "done" and j.get("results"):                      # also when SportyBet knew nothing: the page says so
        out["redirect_to"] = j["redirect_to"]
    if j["status"] == "done" and j.get("ticked") and j.get("received") and not j.get("nothing"):           # with or without stats: the odds are enough for picks
        out["redirect_to"] = j["redirect_to"]
    if j["status"] == "done" and j.get("league_import") and not j.get("check") and (j.get("received") or not j.get("calendar")):
        out["redirect_to"] = j.get("redirect_to") or url_for("simple.today_page", **({"step": 2} if today_needs(get_db()) else {}))        # the fixtures, to tick the ones you want
    if j["status"] == "done" and j.get("stats_job") and j.get("sr_received", 0):
        out["redirect_to"] = j.get("redirect_to") or url_for("simple.today_page")                              # stats are in: the decisions and stakes
    return jsonify(**out)


@bp.post("/clear-job")
def clear_job():
    """Clear a stuck or stale queued job so the next fetch starts fresh."""
    _from_app()
    con = get_db()
    j = _job(con)
    if j and j["status"] in ("waiting", "fetching"):
        j["status"] = "cancelled"
        _save(con, j)
        return jsonify(ok=True, msg="Stale job cleared. Try fetching again.")
    return jsonify(ok=True, msg="No stale job to clear.")


def odds_check(con, j):
    """The picks of a code just made: odds and chance when it was built, and now, after the games were fetched again
    in the same trip. A pick missing now is suspended or no longer offered."""
    import math
    rows = j["check"]
    now = store.find_picks(con, [r["sel"] for r in rows])
    fetched = set(j.get("fetched", []))
    out, links = [], j.get("links") or {}
    for r, n in zip(rows, now):
        checked = r["sel"]["eventId"] in fetched
        if not checked:
            state = "unchecked"
        elif n is None:
            state = "gone"
        elif r["odds"] is None:
            state = "new"
        elif abs(n["odds"] - r["odds"]) < 0.005:
            state = "same"
        else:
            state = "up" if n["odds"] > r["odds"] else "down"
        out.append({"part": r.get("part"), "match": r["match"], "label": (n or {}).get("label") or r["label"] or "a pick not saved here",
                    "odds_then": r["odds"], "prob_then": r["prob"], "odds_now": n["odds"] if n else None,
                    "prob_now": n["prob"] if n else None, "state": state})
    total = lambda key: math.prod(x[key] for x in out) if all(x[key] is not None for x in out) and out else None
    count = lambda st: sum(1 for x in out if x["state"] == st)
    made = made_codes(j)
    problems = [m for ok, m in j["msgs"] if not ok][-5:]
    from .simple import bet_words
    return {"swaps": [{**r["swap"], "match": r["match"], "to": bet_words(con, r["sel"]["eventId"], r["label"]), "from": bet_words(con, r["sel"]["eventId"], r["swap"]["from"]), "odds": r["odds"]}
                      for r in rows if r.get("swap")],
            "dropped": [{**d} for d in j.get("dropped") or []],
            "links": {c: links.get(c) or f"https://www.sportybet.com/gh/?shareCode={c}" for c in made}, "problems": problems, "failed": j.get("failed", 0), "n_requests": len(j["requests"]),
            "rows": out, "odds_then": total("odds_then"), "odds_now": total("odds_now"),
            "prob_then": total("prob_then"), "prob_now": total("prob_now"),
            "moved": count("up") + count("down"), "gone": count("gone"), "unchecked": count("unchecked"),
            "code": made[-1] if made else None, "codes": made, "n_make": j.get("n_make") or 1,
            "parts": len({r.get("part") for r in rows}) > 1}