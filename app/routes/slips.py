"""Codes: fetch as many as the person asks for, see which games they share, and check or fix each one. One page with three views."""
import logging
import math
import re
import threading
import time

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, url_for

from .. import store
from ..analysis import check
from ..analysis import codes as review
from ..analysis import shared, today
from ..db import get_db
from ..sources.sportybet import snippets
from . import now_ms, num

bp = Blueprint("slips", __name__)
MOST = 500                                        # codes in one fetch, as far as the Code Hub has them
PAGES = 25                                        # Code Hub pages of one band of odds
LEGS = 50                                         # picks SportyBet takes in one code
FRESH = 1800                                      # a game fetched this many seconds ago is not fetched again
SHOWN = 10                                        # suggested codes
LOOKS = 40                                        # weak picks put to the AI in six hours: a taken out pick can bring another code up, and that must end
BANDS = ((1, 10), (10, 100), (100, None))         # small, middle and big total odds: an even share of each, so one kind of code does not fill the list
PER_PAGE = 14                                     # a Code Hub page holds about 20, of which some cannot be used
MAX_GAMES = 100                                   # games fetched in full after the codes, the most shared first
SET = "slips_set"
CHECKED = "slips_checked"


def _set(con):
    got = store.get_blob(con, SET)
    return got[0] if got else {}


def current(con, which="last"):
    """[code row] to work with: the ones of the last fetch, or every saved one."""
    rows = store.pulled_codes(con)
    if which != "all" and _set(con).get("codes"):
        order = {c: i for i, c in enumerate(_set(con)["codes"])}
        rows = sorted((r for r in rows if r["code"] in order), key=lambda r: order[r["code"]])
    return rows


@bp.get("/slips")
def index():
    from ..analysis import llm
    from .bridge import _job
    con, now = get_db(), now_ms()
    which = "all" if request.args.get("which") == "all" or not _set(con).get("codes") else "last"
    legs_by_code, rows = store.load_all_legs(con), [r for r in current(con, which)]
    rows = [r for r in rows if legs_by_code.get(r["code"])]
    live = {r["code"]: legs_by_code[r["code"]] for r in rows if any((l["start_ms"] or 0) > now for l in legs_by_code[r["code"]])}
    view = "games" if request.args.get("view") == "games" else "codes"
    games, ticked, total, goal = [], None, None, num(request.args, "odds", None)
    least = int(min(max(num(request.args, "min", 2) or 2, 2), 50))
    top, rest, best, weak = [], [], None, 0
    if view == "games":
        games = shared.compare(con, live, now, least)
        if goal:
            goal = min(max(goal, 1.01), 10000)
            ticked, total = shared.for_odds(games, goal)
    elif live:
        done = fixed_all(con, list(live), legs_by_code, now)
        top, best = suggested(done), best_of_all(done)
        names = {d["code"] for d in top}
        rest = sorted((d for d in done if d["code"] not in names), key=lambda d: -((d["after"] or {}).get("prob") or 0))
        weak = len({r["ask"]["id"] for d in top for r in d["rows"] if r.get("ask") and not r.get("ai")}) if len(shared.verdicts(con)) < LOOKS else 0
    j = _job(con) or {}
    return render_template("slips/index.html", rows=rows, view=view, which=which, n_live=len(live), n_all=len(store.pulled_codes(con)), games=games, least=least, goal=goal,
                           ticked=ticked or set(), total=total, key=lambda s: shared._key(s), missing=sum(not g["imported"] for g in games), most=MOST, at=_set(con).get("at"), legs_most=LEGS,
                           asked=_set(con).get("asked"), want=_set(con).get("want") or 20, top=top, rest=rest, best=best, weak=weak, weak_on=_WEAK["on"], ai_on=llm.active(con), n_over=len(rows) - len(live),
                           coming=j["id"] if j.get("slips") and j.get("status") in ("waiting", "fetching") else None)


@bp.get("/slips/fix")
def fix():
    """One code: what should change in it. Without a code, the page with all of them."""
    con, now = get_db(), now_ms()
    one = (request.args.get("code") or "").upper()
    if not one:
        return redirect(url_for("slips.index", which=request.args.get("which")))
    legs_by_code = store.load_all_legs(con)
    aim = "odds" if request.args.get("aim") == "odds" else "chance"
    done = fixed_all(con, [one] if one in legs_by_code else [], legs_by_code, now, aim)
    return render_template("slips/fix.html", done=done, one=one, aim=aim, keep=shared.KEEP)


@bp.post("/slips/fetch")
def fetch():
    """Queue the fetch: the number of codes asked for from SportyBet's Code Hub, or the pasted ones. Their games follow in a second round (chosen())."""
    from .bridge import _save, make_job
    con, f = get_db(), request.form
    typed = [c.upper() for c in re.split(r"[\s,;]+", f.get("codes", "")) if c]
    if f.get("how") == "paste":
        good = list(dict.fromkeys(c for c in typed if re.fullmatch(r"[A-Z0-9]{4,12}", c)))[:MOST]
        if not good:
            return jsonify(error="Paste at least one booking code. Codes are 4 to 12 letters and numbers."), 400
        reqs, want = list(snippets.codes_snippet(good).requests), len(good)
    else:
        good, want = None, num(f, "n", None)
        if not want or not 1 <= want <= MOST:
            return jsonify(error=f"Write how many codes you want, from 1 to {MOST}."), 400
        want = int(want)
        days, lo, hi = int(min(max(num(f, "days", 3) or 3, 1), 7)), num(f, "omin", None), num(f, "omax", None)
        if (num(f, "lmax", 0) or 0) > LEGS:
            return jsonify(error=f"SportyBet takes at most {LEGS} picks in one code, so write {LEGS} or less."), 400
        picks = (int(min(max(num(f, "lmin", 1) or 1, 1), 50)), int(min(max(num(f, "lmax", 50) or 50, 1), 50)))
        if lo and hi and lo > hi:
            lo, hi = hi, lo
        bands = [(lo, hi)] if lo or hi else BANDS
        pages, reqs = min(PAGES, math.ceil(want / len(bands) / PER_PAGE) + 1), []
        for b in bands:
            for r in snippets.hub_snippet(days=days, pages=pages, odds=b, legs=(min(picks), max(picks))).requests:
                name = f"odds {b[0] or 1:g} to {b[1]:g}" if b[1] else f"odds from {b[0] or 1:g}"
                reqs.append({**r, "label": f"{r['label']}, {name}"})
    job = make_job(con, f"{want} booking code{'s' if want != 1 else ''}", reqs)
    job.update(next="slips", slips={"want": want, "codes": good, "had": [c["code"] for c in store.codes(con)], "since": int(time.time())}, ticked=True,
               redirect_to=url_for("slips.index"))
    _save(con, job)
    return jsonify(id=job["id"], n=len(reqs), notes=[])


@bp.get("/slips/results")
def results():
    """How codes and matches ended."""
    from .simple import _fill_counts
    con, now = get_db(), now_ms()
    got = store.get_blob(con, CHECKED)
    asked = got[0] if got else {}
    one = (request.args.get("code") or "").upper()
    if one:
        asked = {"codes": [one], "matches": []}
    _fill_counts(con)
    saved = check.load(con)
    codes = [(c, check.code(con, c, now, saved)) for c in asked.get("codes") or []]
    return render_template("slips/results.html", codes=[r for _, r in codes if r], lost_codes=[c for c, r in codes if not r], matches=[m for m in (check.match(con, e, saved) for e in asked.get("matches") or []) if m],
                           asked=asked, one=one or None, n_made=len(check.made(con)), most=check.MOST, missing=len(check.need(con, asked.get("codes") or [], asked.get("matches") or [], now)))


@bp.post("/slips/check")
def ask_results():
    """Keep what the person wants checked, and queue only what is not known yet: codes never fetched, and games that are over without a score."""
    from .bridge import _save, make_job
    con, f = get_db(), request.form
    how, own = f.get("how"), bool(f.get("mine"))
    if own:                                                  # My codes on the results page: add the ones he pasted, or look at all of them again
        codes, matches, bad = check.read(f.get("what", ""))
        for c in codes[:check.MOST]:
            store.add_my_code(con, c, used=True)
        codes, matches = codes or [m["code"] for m in check.mine(con, now_ms()) if not m["r"] or m["r"]["status"] == "open"], []
        if not codes and not bad:
            return jsonify(error="Every code here is decided already." if check.mine(con, now_ms()) else "Paste a booking code first."), 400
    elif how == "made":
        codes, matches, bad = check.made(con), [], []
    elif how == "again":
        got = store.get_blob(con, CHECKED)
        codes, matches, bad = (got[0].get("codes") or [], got[0].get("matches") or [], []) if got else ([], [], [])
    else:
        codes, matches, bad = check.read(f.get("what", ""))
    codes, matches = codes[:check.MOST], matches[:check.MOST]
    if not codes and not matches:
        return jsonify(error=f"\"{bad[0]}\" is not a booking code or a match number." if bad else "Paste a booking code, a match number or the link of a match page."), 400
    store.put_blob(con, CHECKED, "meta", {"codes": codes, "matches": matches, "at": int(time.time())})
    page = url_for("simple.my_results") if own else url_for("slips.results")
    unknown = [c for c in codes if not check.legs_of(con, c)]
    games = check.need(con, codes, matches, now_ms(), live=own)
    if not unknown and not games:
        return jsonify(go=page)
    reqs = (list(snippets.codes_snippet(unknown).requests) if unknown else []) + (list(snippets.events_snippet(games).requests) if games else [])
    job = make_job(con, "results", reqs)
    job.update(results={"codes": codes, "matches": matches, "live": own, "asked": [g[0] for g in games]}, redirect_to=page)
    if unknown:
        job["next"] = "results"
    _save(con, job)
    return jsonify(id=job["id"], n=len(reqs), notes=[])


def scores_left(con, job):
    """The codes are in: the requests for the games in them that are over and have no score yet."""
    r = job["results"]
    games = [g for g in check.need(con, r["codes"], r["matches"], now_ms(), live=r.get("live", False)) if g[0] not in r["asked"]]
    return list(snippets.events_snippet(games).requests) if games else []


def _spread(rows, want):
    """The asked number of codes, taken in turn from small, middle and big total odds."""
    piles = [[] for _ in BANDS]
    for code, odds in rows:
        piles[next(i for i, (lo, hi) in enumerate(BANDS) if hi is None or odds < hi)].append(code)
    out = []
    while len(out) < want and any(piles):
        for p in piles:
            if p and len(out) < want:
                out.append(p.pop(0))
    return out


def chosen(con, job):
    """The lists are in: keep the number asked for, drop the rest, and return (requests for the games in them, a line for the person)."""
    s, legs = job["slips"], store.load_all_legs(con)
    if s["codes"]:
        keep = [c for c in s["codes"] if legs.get(c)]
    else:
        new = [c for c in sorted(store.codes(con), key=lambda c: -(c.get("popularity") or 0)) if c["source"] == "hub" and c["fetched_at"] >= s["since"] and legs.get(c["code"])]
        new = [c for c in new if any((l["start_ms"] or 0) > now_ms() for l in legs[c["code"]])]
        keep = _spread([(c["code"], math.prod(l["odds"] for l in legs[c["code"]])) for c in new], s["want"])
        for c in new:
            if c["code"] not in keep and c["code"] not in s["had"]:
                store.delete_code(con, c["code"])
    if not keep:
        return [], None
    store.put_blob(con, SET, "meta", {"codes": keep, "want": s["want"], "at": int(time.time())})
    count, names = {}, {}
    for c in keep:
        for e in {l["event_id"] for l in legs[c] if (l["start_ms"] or 0) > now_ms()}:
            count[e] = count.get(e, 0) + 1
        names.update({l["event_id"]: l["match"] for l in legs[c]})
    fresh = _fresh(con)
    least = 1 if len(keep) <= 3 else 2                                     # with many codes only the games they share; a code's own games come when he opens its fix
    wanted = sorted((e for e in count if count[e] >= least), key=lambda e: -count[e])
    todo = [e for e in wanted if e not in fresh]
    more, both = max(0, len(todo) - MAX_GAMES), sum(n >= 2 for n in count.values())
    said = f"{len(keep)} code{'s' if len(keep) != 1 else ''} in" + (f", all SportyBet has of the {s['want']} asked for" if len(keep) < s["want"] and not s["codes"] else f" of the {s['want']} asked for" if len(keep) < s["want"] else "") + f", {both} game{'s' if both != 1 else ''} in two or more of them"
    if more:
        said += f". The {MAX_GAMES} most shared games are fetched in full, {more} others are not"
    con.commit()
    return list(snippets.events_snippet([(e, names[e]) for e in todo[:MAX_GAMES]]).requests), said


def _fresh(con):
    return {r[0] for r in con.execute("SELECT event_id FROM events WHERE full_at>?", (int(time.time()) - FRESH,))}


@bp.post("/slips/prepare")
def prepare():
    """Before one code is fixed: fetch the games in it that are not here yet, so every pick can be checked. Answers {go} when nothing is missing."""
    from .bridge import _save, make_job
    con, c = get_db(), (request.form.get("code") or "").upper()
    page, legs = url_for("slips.fix", code=c), store.load_legs(con, c)
    have = {r[0] for r in con.execute("SELECT event_id FROM events WHERE full_at>?", (int(time.time()) - 12 * 3600,))}
    todo = {l["event_id"]: l["match"] for l in legs if (l["start_ms"] or 0) > now_ms() and l["event_id"] not in have}
    if not todo:
        return jsonify(go=page)
    job = make_job(con, f"the {len(todo)} missing game{'s' if len(todo) != 1 else ''} of {c}", list(snippets.events_snippet(list(todo.items())).requests))
    job.update(ticked=True, slips={"want": 1, "codes": [c], "had": [], "since": 0}, redirect_to=page)
    _save(con, job)
    return jsonify(id=job["id"], n=len(todo), notes=[])


# ---------- every code fixed, the best ones on top ----------
def fixed_all(con, codes, legs_by_code, now, aim="chance"):
    """[{code, rows, before, after, ...}] of every code with a game to come, fixed by the rules and by what the AI said before about their weak picks."""
    codes = [c for c in codes if any((l["start_ms"] or 0) > now for l in legs_by_code.get(c) or [])]
    by_game = shared.options_of(con, {l["event_id"] for c in codes for l in legs_by_code[c]}, now)
    memo, said = {}, shared.verdicts(con) if aim == "chance" else {}
    return [{"code": c, **shared.repair(con, legs_by_code[c], by_game, now, aim, said=said, memo=memo)} for c in codes]


def suggested(done):
    """The best fixed codes: likeliest first, total odds of 1.40 or more, wins at least 1 in 10. Of two that are nearly the same only the better one."""
    good = [d for d in done if d["after"] and d["after"]["prob"] and d["after"]["n"] >= 2 and d["after"]["odds"] >= 1.4 and d["after"]["prob"] >= shared.WORTH]
    good.sort(key=lambda d: -d["after"]["prob"] * d["after"]["odds"] ** 0.5)          # a likely code first, but not only the shortest ones
    out, seen = [], []
    for d in good:
        mine = {shared._key(s) for s in d["sels"]}
        if any(len(mine & o) >= 0.6 * min(len(mine), len(o)) for o in seen):
            continue
        seen.append(mine)
        out.append(d)
        if len(out) == SHOWN:
            break
    return out


def best_of_all(done, goal=5.0):
    """One slip from the picks that stand in two or more fixed codes: the likeliest way to total odds of about 5."""
    n, picks = {}, {}
    for d in done:
        for r in d["rows"]:
            if r["act"] in ("keep", "swap") and (r["new"] or r).get("prob"):
                x = r["new"] or r
                k = shared._key(x["sel"])
                n[k] = n.get(k, 0) + 1
                picks[k] = {"event_id": r["event_id"], "match": r["match"], **{q: x[q] for q in ("say", "odds", "prob", "sel")}}
    from ..analysis import target
    games = {}
    for k, p in picks.items():
        if n[k] >= 2 and p["odds"] >= shared.MIN_ODDS:
            games.setdefault(p["event_id"], []).append({**p, "in": n[k]})
    got = target.best_for_odds(list(games.values()), goal)
    return {"picks": got, **target.totals(got)} if got else None


def _sheets(con, top, now):
    from . import simple
    out = []
    for d in top:
        for r in d["rows"]:
            if r.get("ask") and r["ask"]["id"] not in {x["id"] for x in out}:
                a = r["ask"]
                ev = con.execute("SELECT home, away, sport_id, tournament, start_ms FROM events WHERE event_id=?", (r["event_id"],)).fetchone()
                if ev:
                    g = {"event_id": r["event_id"], "home": ev["home"], "away": ev["away"], "tournament": ev["tournament"], "start_ms": ev["start_ms"]}
                    out.append({**simple._facts(con, g, a["options"], ev["sport_id"] == "sr:sport:2"), "id": a["id"], "slot": "fix"})
    return out


@bp.post("/slips/review")
def review_weak():
    """He told the AI to look at the weak picks of the suggested codes. It goes on until none is left, whatever page he is on."""
    from ..analysis import llm
    which = "all" if request.form.get("which") == "all" else "last"
    if current_app.config.get("TESTING"):
        return jsonify(**_few_weak(get_db(), which))
    if llm.active(get_db()) and not _WEAK["on"]:
        _WEAK.update(on=True, left=None, note=None)
        threading.Thread(target=_all_weak, args=(current_app._get_current_object(), which), daemon=True).start()
    return jsonify(**_WEAK)


@bp.get("/slips/review")
def weak_status():
    return jsonify(**_WEAK)


_WEAK = {"on": False, "left": None, "note": None}


def _all_weak(app, which):
    from ..db import connect
    con = connect(app.config["DB_PATH"])
    try:
        with app.app_context():
            while True:
                got = _few_weak(con, which)
                _WEAK.update(left=got["left"], note=got.get("note"))
                if not got["left"] or got.get("note"):
                    return
    except Exception:
        logging.getLogger("codematch").exception("The check of weak picks stopped")
        _WEAK["note"] = "The check stopped because of a fault in the app."
    finally:
        _WEAK["on"] = False
        con.close()


def _few_weak(con, which):
    """One question to the AI about a few weak picks. A pick in many codes is decided once."""
    from ..analysis import llm
    now = now_ms()
    if not llm.active(con):
        return {"left": 0, "note": None}
    done = fixed_all(con, [r["code"] for r in current(con, which)], store.load_all_legs(con), now)
    todo = [s for s in _sheets(con, suggested(done), now) if s["id"] not in shared.verdicts(con)]
    if not todo or len(shared.verdicts(con)) >= LOOKS:
        return {"left": 0, "note": None}
    got, note = llm.judge(con, todo[:llm.BATCH], "cost", task="audit")
    shared.keep_verdicts(con, got)
    return {"left": len(todo) - len(got) if got else 0, "done": len(got), "note": note if not got else None}


@bp.before_app_request
def one_place():
    """The older code pages say the same things in other words. In the app they all lead here."""
    if not today.STRONG or request.method != "GET":
        return None
    ep = request.endpoint
    if ep == "codes.index":
        return redirect(url_for("simple.today_page") if request.path == "/" else url_for("slips.index"))
    if ep in ("simple.check", "codes.hub"):
        return redirect(url_for("slips.index"))
    if ep == "codes.fixtures":
        return redirect(url_for("slips.index", view="games"))
    if ep == "codes.batch_surgeon":
        return redirect(url_for("slips.fix", code=request.args.get("code") or None))
    if ep == "codes.review_code":
        return redirect(url_for("simple.check_code", code=request.view_args["code"]))
    if ep == "codes.combo":
        return redirect(url_for("simple.build"))
    return None
