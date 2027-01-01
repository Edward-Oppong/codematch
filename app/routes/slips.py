"""Codes: fetch as many as the person asks for, see which games they share, and check or fix each one. One page with three views."""
import math
import re
import time

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from .. import store
from ..analysis import check
from ..analysis import codes as review
from ..analysis import shared, today, weak
from ..db import get_db
from ..sources.sportybet import snippets
from . import now_ms, num

bp = Blueprint("slips", __name__)
MOST = 500                                        # codes in one fetch, as far as the Code Hub has them
PAGES = 25                                        # Code Hub pages of one band of odds
LEGS = 50                                         # picks SportyBet takes in one code
FRESH = 1800                                      # a game fetched this many seconds ago is not fetched again
SHOWN = 6                                         # suggested codes
LOOKS = 90                                        # picks put to the AI in six hours: a taken out pick can bring another code up, and that must end
BANDS = ((1, 10), (10, 100), (100, None))         # small, middle and big total odds: an even share of each, so one kind of code does not fill the list
PER_PAGE = 14                                     # a Code Hub page holds about 20, of which some cannot be used
EACH_PAGE = 20                                    # codes on one page, each with all its games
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
    view = request.args.get("view") if request.args.get("view") in ("games", "each") else "codes"
    games, ticked, total, goal = [], None, None, num(request.args, "odds", None)
    least = int(min(max(num(request.args, "min", 2) or 2, 2), 50))
    top, rest, best, ai, waiting = [], [], None, None, []
    each, page, pages = [], max(1, int(num(request.args, "page", 1) or 1)), 1
    if view == "each":                                           # every code as it is: its games, bets and chances. The AI starts on the page of a fix
        pages = max(1, math.ceil(len(rows) / EACH_PAGE))
        page = min(page, pages)
        memo = {}
        for r in rows[(page - 1) * EACH_PAGE:page * EACH_PAGE]:
            legs = legs_by_code[r["code"]]
            by_game = shared.options_of(con, {l["event_id"] for l in legs}, now)
            d = shared.repair(con, legs, by_game, now)
            about = shared.report(d, legs, now)
            weak.explain(con, d["rows"], legs, memo)
            each.append({"code": r["code"], "rows": d["rows"], **about})
    elif view == "games":
        games = shared.compare(con, live, now, least)
        ai = checked_rows(con, f"shared:{which}:{least}", [o for g in games for o in g["options"] if o["tags"]])
        if llm.active(con):                                      # what the AI has not approved cannot go in a slip
            for g in games:
                for o in g["options"]:
                    o.setdefault("ok", None)
        else:
            for g in games:
                for o in g["options"]:
                    o["ok"] = True
        if goal:
            goal = min(max(goal, 1.01), 10000)
            ticked, total = shared.for_odds([{**g, "options": [o for o in g["options"] if o["ok"]]} for g in games], goal)
    elif live:
        done = fixed_all(con, list(live), legs_by_code, now)
        top, best = suggested(done, llm.active(con)), best_of_all(done)
        names, ai = {d["code"] for d in top}, None
        coming_in = (_job(con) or {}).get("slips") and (_job(con) or {}).get("status") in ("waiting", "fetching")
        if llm.active(con):                                      # only what the AI has checked is suggested
            if any(shared.unseen(d) for d in top) and not coming_in:
                ai = _ai_for(con, which)
                if not ai["on"]:
                    done = fixed_all(con, list(live), legs_by_code, now)
                    top, best = suggested(done, True), best_of_all(done, seen=True)
                    names = {d["code"] for d in top}
            waiting = [d for d in top if shared.unseen(d)]
            top, best = [d for d in top if d not in waiting], best_of_all(done, seen=True)
            ai = ai if waiting else None
        rest = sorted((d for d in done if d["code"] not in names), key=lambda d: -((d["after"] or {}).get("prob") or 0))
    j = _job(con) or {}
    return render_template("slips/index.html", rows=rows, each=each, page=page, pages=pages, lost=_set(con).get("lost") or [] if which == "last" else [], view=view, which=which, n_live=len(live), n_all=len(store.pulled_codes(con)), games=games, least=least, goal=goal,
                           ticked=ticked or set(), total=total, key=lambda s: shared._key(s), missing=sum(not g["imported"] for g in games), most=MOST, at=_set(con).get("at"), legs_most=LEGS,
                           asked=_set(con).get("asked"), want=_set(con).get("want") or 20, top=top, rest=rest, best=best, ai=ai, waiting=len(waiting), ai_on=llm.active(con), n_over=len(rows) - len(live),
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
    from ..analysis import llm
    legs = legs_by_code.get(one) or []
    was = math.prod(l["odds"] for l in legs) if legs else None
    goal = num(request.args, "goal", None)
    if goal and legs:
        goal = min(max(goal, 1.01), 10000)
        d, ai, most = _to_odds(con, one, legs, goal, now)
        was = d["before"]["odds"] if d and d["before"] else was
        if d:
            weak.explain(con, d["rows"], legs)
        return render_template("slips/fix.html", ai=ai, ai_on=llm.active(con), done=[d] if d else [], one=one, aim="goal", goal=goal, was=was, most=most, keep=shared.KEEP, text=_text(one, d) if d and not ai else None)
    get = lambda: fixed_all(con, [one] if one in legs_by_code else [], legs_by_code, now, aim)
    done, ai = get(), None
    if llm.active(con) and any(r.get("ask") and r["act"] in ("keep", "swap") for d in done for r in shared.unseen(d)):
        ai = _ai_for(con, "last", one, aim)
        done = done if ai["on"] else get()
        ai = ai if any(r.get("ask") and r["act"] in ("keep", "swap") for d in done for r in shared.unseen(d)) else None
    for d in done:
        weak.explain(con, d["rows"], legs)
    return render_template("slips/fix.html", ai=ai, ai_on=llm.active(con), done=done, one=one, aim=aim, goal=None, was=was, most=None, keep=shared.KEEP, text=_text(one, done[0]) if done and not ai else None)


def _to_odds(con, code, legs, goal, now, again=False):
    """(the code rebuilt to these total odds, what the AI is doing, the most its games can reach). Only shown when the AI has approved every pick in it: a bet it does not
    want gives way to the next best way."""
    from ..analysis import llm, review, supervisor
    from . import simple
    from .activity import work_on
    name = f"goal:{code}:{goal:g}"

    def look(c, ask):
        by_game, refused, note = shared.options_of(c, {l["event_id"] for l in legs}, now), set(), None
        bb = {l["event_id"]: l.get("sport_id") == "sr:sport:2" for l in legs}
        for _ in range(12):
            d, got = shared.to_odds(c, legs, by_game, now, goal, refused)
            if not d:
                return None, got, None, True
            sheets = [simple._facts(c, x, [x], bb[x["event_id"]]) for x in got]
            said, note = review.complete(c, sheets, "cost", task="slip", wait=True) if ask else (review.saved(c, sheets, "cost", "slip"), None)
            no = {shared._key(x["sel"]) for x in got if (said.get(x["event_id"]) or {"choice": 0})["choice"] is None}
            if not no:
                for r in d["rows"]:
                    if r["act"] in ("keep", "swap") and r["event_id"] in said:
                        r["ai"] = said[r["event_id"]]["reason"] or "Approved."
                supervisor.remember_approved(c, [(x["sel"], x["odds"]) for x in got if x["event_id"] in said])
                return d, None, note, all(x["event_id"] in said for x in got)
            refused |= no
        return None, None, None, True
    d, most, _, done = look(con, False)
    if d:
        d["code"] = code
    if done or not llm.active(con):
        return d, None, most

    def check(own, tell):
        _, _, note, ok = look(own, True)
        return None if ok else note or "It gave no usable answer for one of the picks."
    ai = {**work_on(name, check, again), "name": name}
    if not ai["on"]:
        d, most, _, done = look(con, False)
        if d:
            d["code"] = code
        if done:
            return d, None, most
    return d, ai, most


def _text(code, d):
    """The review in plain text, to send to the person whose code it is."""
    if not d.get("after") or not d.get("before"):
        return None
    wins = lambda p: (f"wins about {p:.0%} of the time" if p >= 0.1 else f"wins about 1 time in {1 / p:.0f}") if p else "chance not known"
    out = [f"Review of code {code}", f'Your code: total odds {d["before"]["odds"]:.2f} from {d["before"]["n"]} picks, {wins(d["before"]["prob"])}.', ""]
    for r in d["rows"]:
        x = r["new"] or r
        bet = f'{x["say"]} @ {x["odds"]:.2f}'
        out.append(f'{r["match"]}: ' + (f"keep {bet}" if r["act"] == "keep" else f'change "{r["say"]}" to {bet}' if r["act"] == "swap" else f'not checked, {bet}' if r["act"] == "unknown" else f'take out "{r["say"]}"' + (f' ({r["why"]})' if r["why"] else "")) + (f'\n  Why: {r["because"]}' if r.get("because") and r["act"] != "keep" else ""))
    return "\n".join(out + ["", f'Fixed: total odds {d["after"]["odds"]:.2f} from {d["after"]["n"]} picks, {wins(d["after"]["prob"])}.', "These are chances, not promises. Any code can lose. Only play what you can afford to lose. 18+"])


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
               redirect_to=url_for("slips.index", view="each") if good else url_for("slips.index"))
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
    store.put_blob(con, SET, "meta", {"codes": keep, "want": s["want"] if not s["codes"] else _set(con).get("want") or 20, "at": int(time.time()), "lost": [c for c in s["codes"] or [] if c not in keep]})
    count, names = {}, {}
    for c in keep:
        for e in {l["event_id"] for l in legs[c] if (l["start_ms"] or 0) > now_ms()}:
            count[e] = count.get(e, 0) + 1
        names.update({l["event_id"]: l["match"] for l in legs[c]})
    fresh = _fresh(con)
    least = 1 if s["codes"] or len(keep) <= 3 else 2                                     # with many codes only the games they share; a code's own games come when he opens its fix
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
    goal = num(request.form, "goal", None)
    if "goal" in request.form and not (goal and 1.01 <= goal <= 10000):
        return jsonify(error="Write the total odds you want, like 5."), 400
    page, legs = url_for("slips.fix", code=c, goal=f"{goal:g}" if goal else None), store.load_legs(con, c)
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
    memo, said = {}, shared.verdicts(con)
    return [{"code": c, **shared.repair(con, legs_by_code[c], by_game, now, aim, said=said, memo=memo)} for c in codes]


def suggested(done, ai=False):
    """The best fixed codes: likeliest first, total odds of 1.40 or more, wins at least 1 in 10. Of two that are nearly the same only the better one."""
    good = [d for d in done if not (ai and (d["unknown"] or d["blind"])) and d["after"] and d["after"]["prob"] and d["after"]["n"] >= 2 and d["after"]["odds"] >= 1.4 and d["after"]["prob"] >= shared.WORTH]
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


def best_of_all(done, goal=5.0, seen=False):
    """One slip from the picks that stand in two or more fixed codes: the likeliest way to total odds of about 5."""
    n, picks = {}, {}
    for d in done:
        for r in d["rows"]:
            if r["act"] in ("keep", "swap") and (r["new"] or r).get("prob") and (r["ai"] or not seen):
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
            if r.get("ask") and not r["ai"] and r["act"] in ("keep", "swap") and r["ask"]["id"] not in {x["id"] for x in out}:
                a = r["ask"]
                ev = con.execute("SELECT home, away, sport_id, tournament, start_ms FROM events WHERE event_id=?", (r["event_id"],)).fetchone()
                if ev:
                    g = {"event_id": r["event_id"], "home": ev["home"], "away": ev["away"], "tournament": ev["tournament"], "start_ms": ev["start_ms"]}
                    out.append({**simple._facts(con, g, a["options"], ev["sport_id"] == "sr:sport:2"), "id": a["id"], "slot": "fix"})
    return out


@bp.post("/slips/review")
def review_weak():
    """Try again, after the AI could not finish."""
    con, one = get_db(), (request.args.get("code") or "").upper()
    which, aim = "all" if request.args.get("which") == "all" else "last", "odds" if request.args.get("aim") == "odds" else "chance"
    goal, legs = num(request.args, "goal", None), store.load_legs(con, one) if one else []
    if goal and legs:
        _to_odds(con, one, legs, goal, now_ms(), again=True)
        return redirect(url_for("slips.fix", code=one, goal=f"{goal:g}"))
    _ai_for(con, which, one, aim, again=True)
    return redirect(url_for("slips.fix", code=one, aim=aim) if one else url_for("slips.index", which=which))


LISTED = 30                                       # picks of one list the AI looks at, from the top


def checked_rows(con, name, rows, match=None):
    """Mark each row (sel, odds) with ok: True when the AI approved it, False when it left it out (no says why), None when it has not looked. It starts on the first
    LISTED of them by itself. Returns what the AI is doing, or None when nothing is left to do. With the AI off every ok is None."""
    from ..analysis import llm, supervisor
    from .activity import work_on
    rid = lambda r: "row:" + "|".join(map(str, shared._key(r["sel"])))

    def mark(c):
        seen = shared.verdicts(c)
        for r in rows:
            v = seen.get(rid(r))
            r["ok"] = v["choice"] is not None if v else True if supervisor._approved(c, r["sel"], r) else None
            r["no"] = (v["reason"] or "it gave no reason.") if v and v["choice"] is None else None
        return [r for r in rows[:LISTED] if r["ok"] is None and r.get("odds")]
    if not llm.active(con):
        for r in rows:
            r["ok"] = r["no"] = None
        return None
    if not mark(con):
        return None

    def check(own, tell):
        while True:
            todo = mark(own)
            tell(len(todo))
            if not todo:
                return None
            if len(shared.verdicts(own)) >= LOOKS:
                return f"It has checked {LOOKS} picks in the last six hours. The rest waits, so your free limit lasts."
            part, units, cache = todo[:llm.BATCH], [], {}
            for r, p in zip(part, store.find_picks(own, [r["sel"] for r in part])):
                ev = supervisor._event(own, r["sel"]["eventId"])
                if ev and p:
                    bb = str(ev.get("sport_id") or "") == "sr:sport:2"
                    units.append(supervisor.unit(own, rid(r), ev, [supervisor.option(p["label"], ev.get("home"), ev.get("away"), bb, p["odds"], p["prob"], p.get("push_prob"), own, p)], cache))
            got, note = llm.judge(own, units, "cost", task="slip") if units else ({}, None)
            if units and not got:
                return note or "It gave no usable answer."
            blind = {rid(r): {"choice": None, "reason": "Its game is not fetched, so it could not be checked."} for r in part if rid(r) not in {u["id"] for u in units}}
            shared.keep_verdicts(own, {**got, **blind})
            supervisor.remember_approved(own, [(r["sel"], r["odds"]) for r in part if (got.get(rid(r)) or {}).get("choice") is not None])
    ai = {**work_on(name, check), "name": name}
    return ai if mark(con) else None


@bp.post("/review/again")
def again():
    """A list the AI could not finish: once more."""
    from .activity import _WORK
    back, name = request.args.get("back") or "", request.args.get("name") or ""
    if name in _WORK and not _WORK[name]["on"]:
        _WORK.pop(name, None)
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("slips.index"))


def _ai_for(con, which, one="", aim="chance", again=False):
    """The AI checks the picks of one code, or of the codes that could be suggested, until every pick is decided."""
    from .activity import work_on
    name = f"codes:{one or which}:{aim}"

    def check(own, tell):
        while True:
            got = _few(own, which, one, aim)
            tell(got["left"])
            if not got["left"] or got["note"]:
                return got["note"]
    return {**work_on(name, check, again), "name": name}


def _few(con, which, one="", aim="chance"):
    """One question to the AI about a few picks. A pick in many codes is decided once. The first code is finished before the next one."""
    from ..analysis import llm, supervisor
    now, legs = now_ms(), store.load_all_legs(con)
    done = fixed_all(con, [one] if one else [r["code"] for r in current(con, which)], legs, now, aim)
    seen = shared.verdicts(con)
    todo = [s for s in _sheets(con, done if one else suggested(done, True), now) if s["id"] not in seen]
    if not todo:
        return {"left": 0, "note": None}
    if len(seen) >= LOOKS:
        return {"left": len(todo), "note": f"It has checked {LOOKS} picks of codes in the last six hours. The rest waits, so your free limit lasts."}
    got, note = llm.judge(con, todo[:llm.BATCH], "cost", task="audit")
    shared.keep_verdicts(con, got)
    bets = {r["ask"]["id"]: r["ask"]["options"] for d in done for r in d["rows"] if r.get("ask")}
    supervisor.remember_approved(con, [(o["sel"], o["odds"]) for i, v in got.items() if v["choice"] is not None for o in [bets[i][v["choice"]]]])
    return {"left": len(todo) - len(got), "note": None if got else note or "It gave no usable answer."}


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
