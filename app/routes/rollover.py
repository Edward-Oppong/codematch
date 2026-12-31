"""The Rollover page. The rules are in analysis/rollover.py; the pick of the day is one the AI already decided on Value Singles."""
import datetime

from flask import Blueprint, redirect, render_template, request, url_for

from .. import store
from ..analysis import choice, llm, words
from ..analysis import review as supervise
from ..analysis import rollover as plan_
from ..db import get_db
from ..sources.sportybet import snippets
from . import now_ms, num

bp = Blueprint("rollover", __name__)
LOW, HIGH = 1.15, 1.60


def pick_of_today(con, skip=()):
    """(the best priced pick that starts today and was approved, None) or (None, why there is none)."""
    from . import simple
    now, best, seen, waiting = now_ms(), None, 0, 0
    for sport in ("fb", "bb"):
        f = choice.parse({}, None, sport)
        games = simple.find(con, sport, now + 15 * 60000, now + 86400000, f)
        plan, _, _, said, _ = simple.decide(con, sport, "cost", games, f, lambda sheets: (supervise.saved(con, sheets, "cost"), None))
        for g, opts in plan:
            seen += 1
            v = said.get(g["event_id"])
            if llm.active(con) and not v:
                waiting += 1
                continue
            if v and v["choice"] is None or g["event_id"] in skip:
                continue
            for c in [opts[v["choice"]]] if v else opts:
                if not LOW <= c["odds"] <= HIGH or c["push"] or best is not None and c["cost"] >= best["cost"]:
                    continue
                best = {**c, "sport_id": "sr:sport:2" if sport == "bb" else "sr:sport:1", "reviewed": bool(v), "say": words.say(c["label"], c["home"], c["away"], c, sport == "bb")}
    if best:
        return best, None
    if not seen:
        return None, "No game with a good bet starts in the next 24 hours. Get today's leagues on Value Singles, or skip today."
    return None, "The AI has not decided today's games yet. Open Value Singles and let it finish." if waiting else "No pick is good enough today, so today is skipped. That is part of the plan."


@bp.route("/rollover/", methods=["GET", "POST"])
def index():
    con, wrong = get_db(), None
    d = plan_.load(con)
    p = plan_.now(d)
    if request.method == "POST":
        do = request.form.get("do")
        if do == "start" and not p:
            amount, days = num(request.form, "amount", None), num(request.form, "days", 3) or 3
            if not amount or amount <= 0:
                wrong = "Write the amount you want to start with."
            else:
                plan_.start(d, round(amount, 2), days, bool(request.form.get("practice")))
        elif do == "take" and p:
            c, _ = pick_of_today(con)
            if c and c["event_id"] == request.form.get("event"):
                plan_.take(p, {k: c[k] for k in ("event_id", "match", "say", "label", "odds", "prob", "sel", "odesc", "start_ms", "sport_id")})
        elif do in ("stop", "half", "all") and p:
            plan_.go_on(p, do)
        elif do == "end" and p and p["state"] != "playing":
            p["state"] = "stopped"
        elif do in ("won", "lost", "void") and p and p["state"] == "playing" and p["steps"][-1].get("needs_you"):
            plan_.judge(con, p, mark=do)
        if not wrong:
            plan_.save(con, d)
            return redirect(url_for("rollover.index"))
    if p and plan_.judge(con, p):
        plan_.save(con, d)
    pick, why = pick_of_today(con) if p and p["state"] == "ready" or not p else (None, None)
    step = p["steps"][-1] if p and p["steps"] else None
    over = step and p["state"] == "playing" and (step["start_ms"] or 0) + 2.5 * 3600000 < now_ms()
    amount = p["pot"] if p and p["pot"] else num(request.args, "amount", 50) or 50
    return render_template("simple/rollover.html", p=p, last=d["plans"][-1] if d["plans"] and not p else None, step=step, pick=pick, why=why, wrong=wrong, practised=plan_.practised(d), days=plan_.DAYS,
                           table=plan_.table(min(amount, 1e6), pick and pick["odds"], pick and pick["prob"]), amount=amount, odds=pick["odds"] if pick else plan_.TYPICAL[0], prob=pick["prob"] if pick else plan_.TYPICAL[1],
                           score=snippets.events_snippet([(step["event_id"], step["match"])]) if over else None, today=datetime.date.today())
