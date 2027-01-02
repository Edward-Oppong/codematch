"""The Rollover page. The rules are in analysis/rollover.py; the slip of the day is found here, like in the Parlay Builder, and checked by the AI."""
import datetime
import json
import math

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from .. import store
from ..analysis import choice, llm, review, supervisor, target, today, words
from ..analysis import rollover as plan_
from ..db import get_db
from ..sources.sportybet import snippets
from . import now_ms, num

bp = Blueprint("rollover", __name__)
DAY = 86400000


def _window(p):
    """(start, end) of the games the next slip may use: today, or the day after the last slip, so there is one slip a day."""
    start = now_ms() + 15 * 60000
    if p["steps"]:
        last = max(c["start_ms"] or 0 for c in plan_.picks(p["steps"][-1]))
        start = max(start, (last // DAY + 1) * DAY)
    return start, (start // DAY + 1) * DAY


def slip_of_the_day(con, p, ask=False, others=frozenset()):
    """The slip without the games of his other plans. Only when that gives none, one that shares games with them, and the page says so."""
    s, why = _slip(con, p, ask, others)
    if s or not others:
        return s, why
    s, _ = _slip(con, p, ask, frozenset())
    return ({**s, "shared": True}, None) if s else (None, why)


def _slip(con, p, ask, others):
    """({picks, odds, prob, ret}, None) or (None, why there is none). The likeliest way to the odds this day needs; a game the AI refuses gives way to another."""
    # ask: the AI looks at picks it has not decided yet. Else only what it decided before counts.
    from . import simple
    start, end = _window(p)
    when = datetime.datetime.fromtimestamp(start / 1000, datetime.timezone.utc).strftime("%d/%m/%Y")
    pool, bb_of, n, _ = simple._pool(con, ("fb", "bb"), start, end, {**choice.parse({}, None, "fb"), "lo": plan_.LOWEST, "minp": choice.WIDER}, set(others))
    if not pool:
        return None, f"No fetched game with a good bet on {when}. Press the button to get the fixtures. If there is still none, skip the day: that is part of the plan."
    goal, got, said, note, strong = plan_.need(p), [], {}, None, True
    full = bool(p.get("target")) and len(p["steps"]) + 1 >= p["days"]
    known = {g[0]["event_id"] for g in pool if today.stats_state(con, g[0])[0] == "found"}
    for turn in range(TURNS):
        got, strong = plan_.build([g for g in pool if g[0]["event_id"] in known], goal, full) if known else ([], False)
        if not (got and strong):                                 # games whose team stats the AI can read go first, as long as they give a strong slip
            got, strong = plan_.build(pool, goal, full)
        sheets = [simple._facts(con, c, [c], bb_of[c["event_id"]]) for c in got]
        said, note = ({}, None) if not got else review.complete(con, sheets, "cost", task="slip", wait=True) if ask else (review.saved(con, sheets, "cost", "slip") if llm.active(con) else {}, None)
        out = {e for e, v in said.items() if v["choice"] is None}
        if not out:
            break
        pool, got = [g for g in pool if g[0]["event_id"] not in out], []
    if not got:
        return None, f"The good games of {when} can't reach total odds of {goal:.2f}. Get the fixtures again, add more leagues on Value Singles, or skip the day."
    supervisor.remember_approved(con, [(c["sel"], c["odds"]) for c in got if c["event_id"] in said])
    seen = {x["id"] for x in sheets if (x.get("stats") or {}).get("found")}
    none = {c["event_id"] for c in got if c["event_id"] not in seen and today.stats_state(con, c)[0] == "none"}
    rows = [{**{k: c[k] for k in ("event_id", "match", "label", "odds", "prob", "sel", "odesc", "start_ms")}, "sport_id": "sr:sport:2" if bb_of[c["event_id"]] else "sr:sport:1",
             "say": words.say(c["label"], c["home"], c["away"], c, bb_of[c["event_id"]]), "why": (said.get(c["event_id"]) or {}).get("reason"), "ok": c["event_id"] in said,
             "stats": "in" if c["event_id"] in seen else "none" if c["event_id"] in none else "missing"}
            for c in sorted(got, key=lambda c: c["start_ms"] or 0)]
    return {"picks": rows, "when": when, "note": note, "strong": strong, "need": goal, "id": _id(rows), **target.totals(got)}, None


TURNS = 8                       # times the slip is built again without the games the AI refused


def ready_slip(con, p, others, again=False):
    """(slip, why there is none, what the AI is doing or None). A slip is only shown when the AI has approved every pick in it."""
    from . import activity
    s, why = slip_of_the_day(con, p, others=others)
    if not s or not llm.active(con) or all(c["ok"] for c in s["picks"]):
        return s, why, None
    name = f'rollover:{p["id"]}:{len(p["steps"])}'

    def check(own, tell):
        got, _ = slip_of_the_day(own, p, True, others)
        return (got["note"] or "It gave no usable answer for one of the picks.") if got and not all(c["ok"] for c in got["picks"]) else None
    ai = {**activity.work_on(name, check, again), "name": name}
    if not ai["on"]:
        s, why = slip_of_the_day(con, p, others=others)
        if not s or all(c["ok"] for c in s["picks"]):
            return s, why, None
    return None, None, ai


def _id(rows):
    return ",".join(sorted(f'{r["event_id"]}|{r["sel"]["marketId"]}|{r["sel"].get("specifier") or ""}|{r["sel"]["outcomeId"]}' for r in rows))


def _asked(a):
    """(what he wrote, the ways to do it, what is wrong)."""
    f = {"amount": num(a, "amount", None), "how": "odds" if a.get("how") == "odds" else "target", "target": num(a, "target", None), "odds": num(a, "odds", None),
         "d1": int(num(a, "d1", 3) or 3), "d2": int(num(a, "d2", 0) or 0)}
    f["d2"] = f["d2"] or f["d1"]
    if "amount" not in a:
        return f, [], None
    if not f["amount"] or f["amount"] <= 0:
        return f, [], "Write the amount you want to start with."
    if not 1 <= f["d1"] <= f["d2"] <= plan_.DAYS:
        return f, [], f"Write the days from 1 to {plan_.DAYS}, the lower number first."
    if f["how"] == "target" and (not f["target"] or f["target"] <= f["amount"]):
        return f, [], "The target must be more than the amount you start with."
    if f["how"] == "odds" and not (f["odds"] and plan_.LEAST <= f["odds"] <= 20):
        return f, [], f"Write total odds a day from {plan_.LEAST:.2f} to 20."
    ways = plan_.options(f["amount"], f["d1"], f["d2"], f["target"] if f["how"] == "target" else None, f["odds"] if f["how"] == "odds" else None)
    return f, ways, None if ways else "That target needs fewer days than that. Write a lower number of days."


def _likeliest(ways):
    """The way that stands out by its chance, or None when they are all about the same."""
    top = max(ways, key=lambda w: w["chance"], default=None)
    return top if top and top["chance"] >= min(w["chance"] for w in ways) * 1.1 else None


def _take(p, s):
    return plan_.take(p, [{k: v for k, v in c.items() if k not in ("ok", "stats")} for c in s["picks"]])


@bp.post("/rollover/code")
def code():
    """One press: the slip of the day is taken and its booking code is asked for. For a slip already taken: only the code."""
    from .codes import make_code
    con = get_db()
    d = plan_.load(con)
    p = plan_.now(d, request.args.get("plan"))
    if not p or p["state"] not in ("ready", "playing"):
        return jsonify(error="There is no slip to make a code for."), 400
    s = None
    if p["state"] == "ready":
        s, why, _ = ready_slip(con, p, plan_.taken(d, p))
        if not s:
            return jsonify(error=why or "The AI has not checked every pick of this slip yet. Reload this page."), 400
        if s["id"] != request.form.get("slip"):
            return jsonify(error="The odds moved and the slip is a different one now. Reload this page to see it."), 400
    rows = s["picks"] if s else plan_.picks(p["steps"][-1])
    day = len(p["steps"]) + (1 if s else 0)
    got = make_code([json.dumps(c["sel"]) for c in rows], rollover={"plan": p["id"], "day": day})
    if not isinstance(got, tuple) and s:                          # only when the code could be asked for
        _take(p, s)
        plan_.save(con, d)
    return got


def code_made(con, j, code):
    """SportyBet made the code of a day: the day keeps it, with the picks and odds that are really in it, so the plan is followed by what he can bet."""
    from .simple import bet_words
    d = plan_.load(con)
    p = plan_.now(d, j["rollover"]["plan"])
    if not p or p["state"] != "playing" or p["id"] != j["rollover"]["plan"] or len(p["steps"]) != j["rollover"]["day"]:
        return
    step, rows = p["steps"][-1], j.get("check") or []
    old = {c["event_id"]: c for c in plan_.picks(step)}
    new = []
    for r, n in zip(rows, store.find_picks(con, [r["sel"] for r in rows])):
        was, n = old.get(r["sel"]["eventId"]), n or {}
        if was:
            c = {**was, "odds": n.get("odds") or r["odds"] or was["odds"], "prob": n.get("prob") or r["prob"] or was["prob"]}
            if r.get("swap") and not r["swap"]["same"]:
                c.update(sel=r["sel"], label=r["label"], odesc=n.get("odesc") or was["odesc"], say=bet_words(con, r["sel"]["eventId"], r["label"]), why=None)
            new.append(c)
    if not new:
        return
    notes = [f'{r["match"]}: the bet was changed to {bet_words(con, r["sel"]["eventId"], r["label"])}, because {r["swap"]["why"]}.' for r in rows if r.get("swap") and not r["swap"]["same"]]
    inside, said = {c["event_id"] for c in new}, {x["match"]: x["why"] for x in j.get("dropped") or []}
    notes += [f'{c["match"]} is not in the code{", because " + said[c["match"]] if c["match"] in said else ", because it did not pass the last check"}.' for e, c in old.items() if e not in inside]
    step.update(picks=new, code=code, link=(j.get("links") or {}).get(code) or f"https://www.sportybet.com/gh/?shareCode={code}", notes=notes,
                odds=math.prod(c["odds"] for c in new), prob=math.prod(c["prob"] for c in new))
    plan_.save(con, d)


@bp.route("/rollover/", methods=["GET", "POST"])
def index():
    con = get_db()
    d = plan_.load(con)
    pid = request.args.get("plan")
    p = None if request.args.get("new") or "amount" in request.args else plan_.now(d, pid)
    room = len(plan_.alive(d)) < plan_.PLANS
    form, ways, wrong = _asked(request.form if request.method == "POST" and request.form.get("do") == "start" else request.args)
    if request.method == "POST":
        do = request.form.get("do")
        if do == "start" and room and not wrong:
            by_target = form["how"] == "target"
            p = plan_.start(d, round(form["amount"], 2), form["d1"], bool(request.form.get("practice")), round(form["target"], 2) if by_target else None, None if by_target else form["odds"])
        elif do == "take" and p and p["state"] == "ready":
            s, _, _ = ready_slip(con, p, plan_.taken(d, p))
            if s and s["id"] == request.form.get("slip"):
                _take(p, s)
        elif do == "ask" and p and p["state"] == "ready":
            ready_slip(con, p, plan_.taken(d, p), again=True)
        elif do == "delete":
            q = p or next((q for q in d["plans"] if str(q["id"]) == str(pid)), None) or (None if plan_.alive(d) else next((q for q in d["plans"][::-1] if not q.get("gone")), None))
            if q:
                plan_.delete(d, q)
                plan_.save(con, d)
            return redirect(url_for("rollover.index"))
        elif do == "back" and p:
            plan_.undo(p, now_ms())
        elif do in ("stop", "half", "all") and p:
            plan_.go_on(p, do)
        elif do == "end" and p and p["state"] != "playing":
            p["state"] = "stopped"
        elif do in ("won", "lost", "void") and p and p["state"] == "playing":
            i = int(num(request.form, "pick", 0) or 0)
            rows = plan_.picks(p["steps"][-1])
            if 0 <= i < len(rows) and (rows[i].get("needs_you") or (rows[i].get("start_ms") or 0) < now_ms() - 2 * 3600000):
                plan_.judge(con, p, mark=do, which=i)
        if not wrong:
            plan_.save(con, d)
            return redirect(url_for("rollover.index", plan=p["id"] if p else pid))
    changed = False
    for q in plan_.alive(d):                                     # every plan, so the tabs are right
        if q["state"] == "playing" and (plan_.judge(con, q) or any(c.get("needs_you") for c in plan_.picks(q["steps"][-1]))):
            changed, q["news"] = True, q["state"] not in plan_.ALIVE
    over = [q for q in d["plans"] if q["state"] not in plan_.ALIVE and not q.get("gone")]
    last = next((q for q in over if str(q["id"]) == pid), None) or (over[-1] if over and not plan_.alive(d) else None)
    if p and p["state"] not in plan_.ALIVE:
        last, p = p, None
    if last and last.pop("news", None):
        changed = True
    if changed:
        plan_.save(con, d)
    slip, why, ai = ready_slip(con, p, plan_.taken(d, p)) if p and p["state"] == "ready" else (None, None, None)
    step = p["steps"][-1] if p and p["steps"] else None
    due = [(c["event_id"], c["match"]) for c in plan_.picks(step) if not c.get("needs_you") and c.get("status") not in ("won", "lost", "void")
           and (c["start_ms"] or 0) + 2.5 * 3600000 < now_ms()] if step and p["state"] == "playing" else []
    return render_template("simple/rollover.html", p=p, last=last if not p and not request.args.get("new") else None, plans=plan_.alive(d), room=len(plan_.alive(d)) < plan_.PLANS, most_plans=plan_.PLANS, news=[q for q in d["plans"] if q.get("news")], step=step, slip=slip, why=why, wrong=wrong, practised=plan_.practised(d), most=plan_.DAYS,
                           form=form, ways=ways, best=_likeliest(ways), rest=plan_.schedule(p) if p and p["state"] in ("ready", "won") else [],
                           day=datetime.datetime.fromtimestamp(_window(p)[0] / 1000, datetime.timezone.utc).strftime("%d/%m/%Y") if p and p["state"] in ("ready", "won") else None, ai=ai, ended=now_ms() - 2 * 3600000, early=bool(step) and p["state"] == "playing" and min(c.get("start_ms") or 0 for c in plan_.picks(step)) > now_ms(), track=plan_.track, record=plan_.record(d), picks=plan_.picks, need=plan_.need(p) if p else None, score=snippets.events_snippet(due) if due else None)
