"""Codes: fetch as many as the person asks for, see which games they share, and check or fix each one. One page with three views."""
import math
import re
import time

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from .. import store
from ..analysis import check
from ..analysis import codes as review
from ..analysis import shared, today
from ..db import get_db
from ..sources.sportybet import snippets
from . import now_ms, num

bp = Blueprint("slips", __name__)
MOST = 100                                        # codes in one fetch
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
    con, now = get_db(), now_ms()
    which = "all" if request.args.get("which") == "all" or not _set(con).get("codes") else "last"
    legs_by_code, rows = store.load_all_legs(con), []
    for c in current(con, which):
        legs = legs_by_code.get(c["code"]) or []
        if legs:
            s = review.summarise(legs)
            rows.append({**c, **s, "started": sum((l["start_ms"] or 0) <= now for l in legs), "over": all((l["start_ms"] or 0) <= now for l in legs)})
    view = request.args.get("view") if request.args.get("view") in ("codes", "games") else "codes"
    live = {r["code"]: legs_by_code[r["code"]] for r in rows if not r["over"]}
    games, ticked, total, goal = [], None, None, num(request.args, "odds", None)
    least = int(min(max(num(request.args, "min", 2) or 2, 2), 50))
    if view == "games":
        games = shared.compare(con, live, now, least)
        if goal:
            goal = min(max(goal, 1.01), 10000)
            ticked, total = shared.for_odds(games, goal)
    return render_template("slips/index.html", rows=rows, view=view, which=which, n_live=len(live), n_all=len(store.pulled_codes(con)), games=games, least=least, goal=goal,
                           ticked=ticked or set(), total=total, key=lambda s: shared._key(s), missing=sum(not g["imported"] for g in games), most=MOST, at=_set(con).get("at"),
                           asked=_set(con).get("asked"), want=_set(con).get("want") or 20)


@bp.get("/slips/fix")
def fix():
    """Every code of the list, or one, with what should change in it."""
    con, now = get_db(), now_ms()
    one = (request.args.get("code") or "").upper()
    legs_by_code = store.load_all_legs(con)
    codes = [one] if one in legs_by_code else [r["code"] for r in current(con, request.args.get("which") or "last")] if not one else []
    codes = [c for c in codes if any((l["start_ms"] or 0) > now for l in legs_by_code.get(c) or [])][:MOST]
    by_game = shared.options_of(con, {l["event_id"] for c in codes for l in legs_by_code[c]}, now)
    aim = "odds" if request.args.get("aim") == "odds" else "chance"
    done = [{"code": c, **shared.repair(con, legs_by_code[c], by_game, now, aim)} for c in codes]
    done.sort(key=lambda d: (not d["changed"], -((d["after"] or {}).get("prob") or 0)))
    return render_template("slips/fix.html", done=done, one=one, aim=aim, which=request.args.get("which"), keep=shared.KEEP)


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
        picks = (int(min(max(num(f, "lmin", 1) or 1, 1), 50)), int(min(max(num(f, "lmax", 50) or 50, 1), 50)))
        if lo and hi and lo > hi:
            lo, hi = hi, lo
        bands = [(lo, hi)] if lo or hi else BANDS
        pages, reqs = min(10, math.ceil(want / len(bands) / PER_PAGE) + 1), []
        for b in bands:
            for r in snippets.hub_snippet(days=days, pages=pages, odds=b, legs=(min(picks), max(picks))).requests:
                name = f"odds {b[0] or 1:g} to {b[1]:g}" if b[1] else f"odds from {b[0] or 1:g}"
                reqs.append({**r, "label": f"{r['label']}, {name}"})
    job = make_job(con, f"{want} booking code{'s' if want != 1 else ''}", reqs)
    job.update(next="slips", slips={"want": want, "codes": good, "had": [c["code"] for c in store.codes(con)], "since": int(time.time())}, ticked=True,
               redirect_to=url_for("slips.index", view="games"))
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
    how = f.get("how")
    if how == "made":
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
    page = url_for("slips.results")
    unknown = [c for c in codes if not check.legs_of(con, c)]
    games = check.need(con, codes, matches, now_ms())
    if not unknown and not games:
        return jsonify(go=page)
    reqs = (list(snippets.codes_snippet(unknown).requests) if unknown else []) + (list(snippets.events_snippet(games).requests) if games else [])
    job = make_job(con, "results", reqs)
    job.update(results={"codes": codes, "matches": matches, "asked": [g[0] for g in games]}, redirect_to=page)
    if unknown:
        job["next"] = "results"
    _save(con, job)
    return jsonify(id=job["id"], n=len(reqs), notes=[])


def scores_left(con, job):
    """The codes are in: the requests for the games in them that are over and have no score yet."""
    r = job["results"]
    games = [g for g in check.need(con, r["codes"], r["matches"], now_ms()) if g[0] not in r["asked"]]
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
    todo = sorted(count, key=lambda e: -count[e])
    more = max(0, len(todo) - MAX_GAMES)
    both = sum(n >= 2 for n in count.values())
    said = f"{len(keep)} code{'s' if len(keep) != 1 else ''} in" + (f" of the {s['want']} asked for" if len(keep) < s["want"] else "") + f", {both} game{'s' if both != 1 else ''} in two or more of them"
    if more:
        said += f". The {MAX_GAMES} most shared games are fetched in full, {more} others are not"
    con.commit()
    return list(snippets.events_snippet([(e, names[e]) for e in todo[:MAX_GAMES]]).requests), said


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
