"""The four everyday pages: Today, Check a code, Build a slip and My results."""
import datetime
import json
import re
import time

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from .. import store
from ..analysis import codes as review
from ..analysis import disguise, dossier, edge, features, gate, llm, overlap, reasoning, supervisor, record, settle, target, today, words
from ..db import get_db
from ..sources.sportybet import snippets
from . import now_ms, num, weekend_bounds

bp = Blueprint("simple", __name__)
DAYS = {
    "today": (0, 1, "Today"),
    "tomorrow": (1, 2, "Tomorrow"),
    "weekend": (None, None, "Weekend"),
    "3": (0, 3, "3 days"),
    "7": (0, 7, "7 days"),
}
CODE_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
bp.add_app_template_global(words.chance)
bp.add_app_template_global(words.in_ten)
MAX_LEGS = 50                 # SportyBet takes at most this many picks in one code
HUB_KEEP_DAYS = 30            # popular codes are cleared out this long after their last game
MAX_CODES = 10                # codes made in one go, at most (each trip fetches every game again first)


def _window(key, date_val=""):
    if date_val:
        try:
            d = datetime.date.fromisoformat(date_val)
            to_ms = lambda x: int(datetime.datetime(x.year, x.month, x.day, tzinfo=datetime.timezone.utc).timestamp() * 1000)
            return to_ms(d), to_ms(d + datetime.timedelta(days=1))
        except ValueError:
            pass
    if key == "weekend":
        sat, sun = weekend_bounds()
        to_ms = lambda x: int(datetime.datetime(x.year, x.month, x.day, tzinfo=datetime.timezone.utc).timestamp() * 1000)
        return to_ms(sat), to_ms(sun + datetime.timedelta(days=1))
    first, last, _ = DAYS[key if key in DAYS else "3"]
    midnight = datetime.datetime.now(datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    ms = lambda days: int((midnight + datetime.timedelta(days=days)).timestamp() * 1000)
    return ms(first), ms(last)


def _choices(con):
    """Sport, mode, days and optional exact date from the address; the mode is remembered."""
    a = request.args
    sport = "bb" if a.get("sport") == "bb" else "fb"
    mode = a.get("mode")
    if mode in today.MODES:
        store.save_settings(con, mode=mode)
    else:
        mode = store.settings(con).get("mode", "safe")
    date_val = ""
    raw_date = (a.get("date") or "").strip()
    if raw_date:
        try:
            date_val = datetime.date.fromisoformat(raw_date).isoformat()
        except ValueError:
            date_val = ""
    days = "custom" if date_val else (a.get("days") if a.get("days") in DAYS else "3")
    return sport, mode, days, date_val


def _card(c, basketball):
    """A candidate with its everyday wording."""
    why = words.plain_reasons(c["pros"], c["home"], c["away"])
    watch = words.plain_reasons(c["cons"], c["home"], c["away"])
    if c.get("basis") == "prices only" and not basketball:
        watch = watch + ["Based on SportyBet's prices only, no team stats yet."]
    if (c.get("kelly") or 0) > 0 and today._ev(c) > 0.10:
        watch = ["This edge is bigger than real ones usually are, so our estimate may be wrong. Check the team news first."] + watch
    return {**c, "say": words.say(c["label"], c["home"], c["away"], c, basketball),
            "in_ten": words.in_ten(c["prob"]), "why": why[:2], "watch": watch[:2]}


def _facts(con, g, short, basketball):
    """What the judge is told about one game: the options still in the running, in plain words and plain numbers."""
    options = []
    for c in short:
        card = _card(c, basketball)
        options.append({"say": card["say"], "label": c["label"], "odds": round(c["odds"], 2), "bookmaker_chance": round(c["prob"], 3),
                        "our_estimate": round(c["adjusted"], 3), "break_even": round((1.0 - (c.get("push") or 0)) / c["odds"], 3),
                        "engine_verdict": c["verdict"], "good": card["why"], "warnings": card["watch"],
                        "odds_move_pct": round(c["move"], 1) if c.get("move") else 0})
    first = short[0] if short else {}
    stats = dossier.build(con, g["home"], g["away"], "sr:sport:2" if basketball else "sr:sport:1", g["event_id"])
    return {"id": g["event_id"], "match": f'{g["home"]} v {g["away"]}', "tournament": g.get("tournament"),
            "kickoff": g.get("start_ms"), "basis": first.get("basis") or "prices only", "stats": stats, "options": options}


def _with_research(con, facts, rounds=1):
    """Add web notes to the games the app has no stats for. Returns the page note, if any.
    One round looks up at most a few games; 'review every game' asks for several rounds, and answers are saved,
    so each round moves on to the games not yet covered."""
    need = [f for f in facts if not (f.get("stats") or {}).get("found")]
    page_note = None
    for _ in range(max(1, rounds) if need else 0):
        notes, page_note = llm.research(con, need)
        for f in facts:
            if notes.get(f["id"]):
                f["web_notes"] = notes[f["id"]]
        if not page_note or "stopped" in page_note:
            break
    return page_note


@bp.post("/ai-lookup")
def ai_lookup():
    """Let the AI look up the ticked games online and decide them without Sportradar stats. Shown on the card as such."""
    con = get_db()
    eids = [e for e in dict.fromkeys(request.form.getlist("eid")) if e.startswith("sr:match:") and e.split(":")[-1].isdigit()][:40]
    if not eids:
        return redirect(url_for("simple.today_page", ai="none"))
    if not (llm.active(con) and llm.config(con)["research"]):
        return redirect(url_for("simple.today_page", ai="off"))
    for e in eids:
        store.put_blob(con, f"ai_ok:{e.split(':')[-1]}", "meta", {"ts": int(time.time())})
    return redirect(url_for("simple.today_page", ai="on"))


MAX_LISTED = 200
SHOW_FALLBACK = 3             # best bets on offer shown when nothing beats the price


def _flow(con, sport, now):
    """Where the person is on the way to a pick: the games of the next 3 days, which have stats, and which to tick
    first (today's, or the soonest ones when nothing is left today)."""
    sid = "sr:sport:2" if sport == "bb" else "sr:sport:1"
    blocked = store.banned_ids(con)
    rows = [g for g in store.list_events(con, now, _window("3")[1], sport_id=sid) if g["event_id"] not in blocked]
    end_today, games, ready = _window("today")[1], [], 0
    for g in rows:
        st, state_words = today.stats_state(con, g)
        # the same test the picks use, so this count and the picks below never disagree
        both = reasoning.both_teams_known(features.sportradar_match_context(con, g["home"], g["away"], sport_id=sid, event_id=g["event_id"]),
                                          sport == "bb")
        if both:
            ready += 1
            if st == "found":
                continue
            st, state_words = "table", "judged on the league table only, tick it to add recent form"
        elif st == "found":
            st, state_words = "thin", "Sportradar has too few recent games for one of the teams"
        games.append({"eid": g["event_id"], "name": f'{g["home"]} v {g["away"]}', "start_ms": g["start_ms"], "state": st, "words": state_words,
                      "league": f'{g["category"] or ""} {g["tournament"] or ""}'.strip(), "today": (g["start_ms"] or 0) < end_today})
    can = [f for f in games if f["state"] in ("not asked", "asked", "old")]
    first = [f for f in can if f["today"]][:30] or can[:10]
    for f in first:
        f["tick"] = True
    return {"n": len(rows), "ready": ready, "waiting": sum(1 for f in games if f["state"] != "table"), "games": games[:MAX_LISTED], "more": max(0, len(games) - MAX_LISTED),
            "saved_at": max((g["saved_at"] or 0 for g in rows), default=None), "need_stats": today.needs_stats(con),
            "pass": _stats_pass(con)}


def _stats_pass(con):
    from .bridge import stats_pass_until
    return bool(stats_pass_until(con))


@bp.get("/quick")
def today_page():
    con = get_db()
    sport, mode, days, date_val = _choices(con)
    if "days" not in request.args and not date_val:
        days = "today"  # Today is only today's games; other days are on the Every market tab
    start_ms, end_ms = _window(days, date_val)
    now = now_ms()
    games = today.games_with_candidates(con, sport, max(start_ms, now), end_ms, today.settled_calibration(con))
    # Worth a stake: today first, then the next 3 days, then the best bets on offer, named as such
    ahead, fallback = False, {}
    if mode == "value" and not any(today.choose(cands, "value") for _, cands in games):
        if days == "today":
            wider = today.games_with_candidates(con, sport, now, _window("3")[1], today.settled_calibration(con))
            ahead = any(today.choose(cands, "value") for _, cands in wider)
            if ahead or not today.best_available(games):
                games = wider
        fallback = {} if ahead else today.best_available(games)
        if fallback:
            rank = {eid: i for i, eid in enumerate(fallback)}
            games = sorted(games, key=lambda x: rank.get(x[0]["event_id"], len(rank)))
    flow = _flow(con, sport, now)
    other = "pays" if mode == "safe" else "safe"
    worth = sum(1 for _, cands in games if today.choose(cands, "value"))
    near = [{**c, "say": words.say(c["label"], c["home"], c["away"], c, sport == "bb")} for c in today.closest(games)] if mode == "value" else []
    cards, chosen, skipped, saved, held, plan, passed, waiting = [], [], 0, [], {}, [], [], []
    waiting_games = []
    for g, cands in games:
        for k, n in (g.get("held") or {}).items():
            held[k] = held.get(k, 0) + n
        if g.get("waiting_stats"):
            waiting.append(f'{g["home"]} v {g["away"]}')
            st, state_words = today.stats_state(con, g)
            waiting_games.append({"eid": g["event_id"], "name": f'{g["home"]} v {g["away"]}', "state": st, "words": state_words})
            continue
        best = fallback.get(g["event_id"]) or today.choose(cands, mode)
        if not best:
            skipped += 1
            continue
        plan.append((g, cands, best, [best] if fallback else today.shortlist(cands, mode)))
    facts = [_facts(con, g, short, sport == "bb") for g, _, _, short in plan]
    everything = request.args.get("review") == "all"
    web_note = _with_research(con, facts, rounds=6 if everything else 1) if plan and llm.active(con) else None
    verdicts, ai_note = (llm.judge(con, facts, "safe", task="slip") if fallback else llm.judge(con, facts, mode)) if plan else ({}, None)
    ai_note = ai_note or web_note
    cover = [sum(1 for f in facts if (f.get("stats") or {}).get("found")), len(facts)]
    try:
        store.save_settings(con, last_cover=cover)
    except Exception:
        pass                                     # only feeds the Activity panel
    web_by_id = {f["id"]: f.get("web_notes") for f in facts}
    for g, cands, best, short in plan:
        if fallback and len(cards) >= SHOW_FALLBACK:
            skipped += 1                          # a spare that was not needed
            continue
        ai = verdicts.get(g["event_id"])
        if g.get("ai_only") and (not ai or not web_by_id.get(g["event_id"])):
            # no stats, so the AI's online lookup is the only evidence: without notes and a review there is no pick
            waiting.append(f'{g["home"]} v {g["away"]}')
            waiting_games.append({"eid": g["event_id"], "name": f'{g["home"]} v {g["away"]}', "state": "ai",
                                  "words": "the AI found nothing usable online yet, or has not reviewed it"})
            continue
        if ai and ai["choice"] is None:
            passed.append({"match": f'{g["home"]} v {g["away"]}', "reason": ai["reason"]})
            continue
        note = {"unreviewed": True, "reason": "", "confidence": "", "agrees": False} if llm.active(con) and not ai else None
        if ai:
            took = short[ai["choice"]]
            note = {"reason": ai["reason"], "confidence": ai["confidence"], "agrees": took is best}
            best = took
        chosen.append(best)
        saved.append(g.get("saved_at") or 0)
        cards.append({**_card(best, sport == "bb"), "tournament": g.get("tournament"), "ai": note,
                      "nostats": bool(g.get("ai_only"))})
    said = {w["eid"]: w for w in waiting_games}
    for f in flow["games"]:                       # what this page found out about a game says more than its saved state
        if f["eid"] in said and said[f["eid"]]["state"] == "ai":
            f.update(state="ai", words=said[f["eid"]]["words"])
    step = request.args.get("step")
    step = int(step) if step in ("1", "2", "3") else (1 if not flow["n"] else 3 if (flow["ready"] or cards or passed) else 2)
    if step == 2 and not flow["n"]:
        step = 1
    summary = {"picks": len(cards), "left_out": len(passed),
               "agreed": sum(1 for c in cards if c["ai"] and c["ai"].get("agrees")),
               "swapped": sum(1 for c in cards if c["ai"] and not c["ai"].get("agrees") and not c["ai"].get("unreviewed")),
               "unreviewed": sum(1 for c in cards if c["ai"] and c["ai"].get("unreviewed"))}
    record.remember(con, chosen, sport, now)
    cards.sort(key=lambda c: (c["start_ms"] or 0, -c["prob"]))
    shown = [(c["event_id"], c["match"]) for c in cards][:40]
    return render_template(
        "simple/today.html", cards=cards, sport=sport, mode=mode, days=days, date_val=date_val,
        day_names=DAYS, modes=today.MODES, flow=flow, step=step,
        other=other, cover_n=sum(1 for g, _ in games if not g.get("waiting_stats")), worth=worth, near=near, ahead=ahead, fallback=bool(fallback), proof=edge.proven(con) if mode == "value" else None, proof_needed=edge.PROOF_NEEDED, skipped=skipped, passed=passed, everything=everything, cover=cover, summary=summary, ai_note=ai_note, ai_on=llm.active(con), n_games=len(games), waiting=waiting, waiting_games=waiting_games, oldest=min(saved) if saved else None, held=gate.held_text(held),
        refresh=snippets.events_snippet(shown) if shown else None)


CHANCE_FLOORS = (0.90, 0.80, 0.70)      # "each pick wins at least": what Win chance first can ask for
MAX_PICKS = 8


@bp.route("/build")
def build():
    con = get_db()
    _, mode, days, date_val = _choices(con)
    mode = "safe" if mode == "value" else mode          # a slip of several picks is built by chance or by odds
    sport = request.args.get("sport") if request.args.get("sport") in ("fb", "bb") else "both"
    by = request.args.get("by") if request.args.get("by") in ("chance", "odds") else ("odds" if request.args.get("odds") else "chance")
    goal = num(request.args, "odds", None) if by == "odds" else None
    want = int(min(max(num(request.args, "picks", 3) or 3, 1), MAX_PICKS))
    minp = num(request.args, "minp", 0.80)
    minp = min(CHANCE_FLOORS, key=lambda f: abs(f - minp)) if minp else 0.80
    asked = bool(goal) if by == "odds" else request.args.get("picks") is not None
    legs, total, n_games, ladder, short, ai_note = [], None, 0, [], 0, None
    if asked:
        start_ms, end_ms = _window(days, date_val)
        now = now_ms()
        cal = today.settled_calibration(con)
        floor = minp if by == "chance" else (0.65 if mode == "safe" else 0.40)
        pool, sport_of = [], {}
        for s in (("fb", "bb") if sport == "both" else (sport,)):
            for g, cands in today.games_with_candidates(con, s, max(start_ms, now), end_ms, cal):
                usable = [c for c in cands if not c["push"] and c["prob"] >= floor and 1.10 <= c["odds"] <= 10]
                if usable:
                    sport_of[g["event_id"]] = s
                    pool.append(usable)
        n_games = len(pool)
        if by == "odds":
            goal = min(max(goal, 1.01), 1000.0)
            picked = target.best_for_odds(pool, goal) or []
        else:
            picked, ladder = target.most_likely(pool, want)
            short = max(0, want - len(picked))
        for s in ("fb", "bb"):
            record.remember(con, [c for c in picked if sport_of[c["event_id"]] == s], s, now)
        total = target.totals(picked)
        legs = [_card(c, sport_of[c["event_id"]] == "bb") for c in sorted(picked, key=lambda c: c["start_ms"] or 0)]
        facts = [_facts(con, c, [c], sport_of[c["event_id"]] == "bb") for c in picked]
        web_note = _with_research(con, facts) if llm.active(con) else None
        verdicts, ai_note = llm.judge(con, facts, mode, task="slip")
        ai_note = ai_note or web_note
        for leg in legs:
            v = verdicts.get(leg["event_id"])
            if v:
                leg["ai"] = {"reason": v["reason"], "confidence": v["confidence"], "agrees": v["choice"] is not None,
                             "flag": v["choice"] is None}
            elif llm.active(con):
                leg["ai"] = {"unreviewed": True, "reason": "", "confidence": "", "agrees": False, "flag": False}
    return render_template("simple/build.html", legs=legs, total=total, goal=goal, sport=sport, mode=mode, by=by,
                           want=want, minp=minp, floors=CHANCE_FLOORS, ladder=ladder, short=short,
                           asked=asked, days=days, date_val=date_val, day_names=DAYS, modes={k: v for k, v in today.MODES.items() if k != "value"}, n_games=n_games,
                           ai_note=ai_note, ai_on=llm.active(con))


def _code_lists(con):
    """(your codes, newest first; popular Code Hub codes still to be played, most likely first)."""
    now = now_ms()
    store.purge_old_hub(con, now - HUB_KEEP_DAYS * 86400 * 1000)
    legs_by_code = store.load_all_legs(con)
    mine, popular = [], []
    for c in store.pulled_codes(con):
        legs = legs_by_code.get(c["code"], [])
        if not legs:
            continue
        row = {**c, **review.summarise(legs)}
        row["finished"] = bool(row["last"]) and row["last"] + settle.AFTER_KICKOFF_MS < now
        if c.get("source") != "hub":
            mine.append(row)
        elif (row["first"] or 0) >= now and row["joint_prob"] is not None:
            popular.append(row)
    popular.sort(key=lambda r: -r["joint_prob"])
    return mine, popular[:10]


@bp.route("/check", methods=["GET", "POST"])
def check():
    con = get_db()
    snippet, problem = None, None
    if request.method == "POST":
        typed = [c.upper() for c in re.split(r"[\s,;]+", request.form.get("codes", "")) if c]
        good = list(dict.fromkeys(c for c in typed if CODE_RE.match(c)))
        if good:
            snippet = snippets.codes_snippet(good)
        else:
            problem = "That doesn't look like a booking code. Codes are 4 to 12 letters and numbers."
    mine, popular = _code_lists(con)
    return render_template("simple/check.html", codes=mine, popular=popular, snippet=snippet, problem=problem)


@bp.post("/check/popular")
def hub_queue():
    """Queue Code Hub's list for the CodeMatch button; the games in those codes are fetched in the same trip."""
    from .bridge import make_job
    snip = snippets.hub_snippet(days=3, pages=3, odds=(None, None), legs=(1, MAX_LEGS))
    job = make_job(get_db(), "Popular codes", snip.requests, follow="hub_games")
    return jsonify(id=job["id"], n=len(job["requests"]))


@bp.post("/check/<code>/delete")
def delete_code(code):
    store.delete_code(get_db(), code.upper())
    return redirect(url_for("simple.check"))


@bp.post("/check/delete-finished")
def delete_finished():
    con = get_db()
    for c in _code_lists(con)[0]:
        if c["finished"]:
            store.delete_code(con, c["code"])
    return redirect(url_for("simple.check"))


@bp.post("/weigh")
def weigh():
    """Which ticked picks are the same bet in disguise, and which one is kept (shown under the ticked total)."""
    sels = []
    for raw in request.form.getlist("sel")[:200]:
        try:
            s = json.loads(raw)
        except ValueError:
            continue
        if isinstance(s, dict) and all(isinstance(s.get(k), str) and s.get(k) for k in ("eventId", "marketId", "outcomeId")):
            sels.append({k: s.get(k) for k in ("eventId", "marketId", "specifier", "outcomeId")})
    con = get_db()
    kept, notes = disguise.weigh(con, sels, store.settings(con).get("mode", "safe"))
    return jsonify(kept=len(kept), notes=[n["why"] for n in notes])


@bp.post("/make")
def make():
    """Queue 'make a booking code' requests for the CodeMatch button, from ticked picks. More picks than one code
    takes are split into several codes, all made in the same trip. Staking stays with the user, on SportyBet."""
    from .bridge import _save, make_job
    sels, seen = [], set()
    for raw in request.form.getlist("sel"):
        try:
            s = json.loads(raw)
        except ValueError:
            continue
        if isinstance(s, dict) and all(isinstance(s.get(k), str) and s.get(k) for k in ("eventId", "marketId", "outcomeId")) \
                and s["eventId"].startswith("sr:match:"):
            s = {k: s.get(k) for k in ("eventId", "marketId", "specifier", "outcomeId")}
            key = (s["eventId"], s["marketId"], s.get("specifier") or "", s["outcomeId"])
            if key not in seen:
                seen.add(key)
                sels.append(s)
    if not sels:
        return jsonify(error="Tick at least one pick first."), 400
    sels, started = gate.filter_ticked(get_db(), sels)
    if not sels:
        return jsonify(error=(started[0]["why"] if started else "Tick at least one pick first.")), 400
    sels, notes = disguise.weigh(get_db(), sels, store.settings(get_db()).get("mode", "safe"))
    notes = started + notes
    sels, vetted, _state = supervisor.vet_selections(get_db(), sels, store.settings(get_db()).get("mode", "safe"))
    notes = notes + vetted
    if not sels:
        return jsonify(error="Groq left out every ticked pick: " + "; ".join(n["why"] for n in vetted)), 400
    per = int(min(max(num(request.form, "per_code", MAX_LEGS), 1), MAX_LEGS))
    parts = snippets.split_evenly(sels, per)
    if len(parts) > MAX_CODES:
        return jsonify(error=f"That would be {len(parts)} codes; at most {MAX_CODES} are made in one go "
                             f"({MAX_CODES * per} picks at {per} a code)."), 400
    # Fetch every game again first, so the odds are checked against SportyBet's current prices
    con = get_db()
    eids = list(dict.fromkeys(s["eventId"] for s in sels))
    names = store.game_names(con, eids)
    then = store.find_picks(con, sels)
    part_of = {id(s): i for i, p in enumerate(parts, 1) for s in p}
    check = [{"sel": s, "match": names.get(s["eventId"], s["eventId"]), "part": part_of[id(s)],
              **({k: t[k] for k in ("label", "odds", "prob")} if t else {"label": None, "odds": None, "prob": None})}
             for s, t in zip(sels, then)]
    made = [r for i, p in enumerate(parts, 1) for r in snippets.make_code_requests(p, (i, len(parts)))]
    reqs = snippets.events_snippet([(e, names.get(e, e)) for e in eids]).requests + made
    label = made[0]["label"] if len(parts) == 1 else f"make {len(parts)} booking codes ({len(sels)} picks)"
    job = make_job(con, label, reqs, check=check)
    job["n_make"] = len(parts)
    _save(con, job)
    return jsonify(id=job["id"], n=len(reqs), codes=len(parts), notes=[n["why"] for n in notes])


def _sel_of(leg):
    sel = {"eventId": leg["event_id"], "marketId": leg.get("market_id"), "specifier": leg.get("specifier") or "",
           "outcomeId": leg.get("outcome_id")}
    return sel if sel["marketId"] and sel["outcomeId"] else None


def _groq_audit(con, rows, legs, safer, now):
    """Groq decides last on each leg of a pulled code: keep it, take the safer swap, or leave it out.
    The audit and the surgeon propose; Groq chooses. Sets row['ai'], row['sel'] and row['use']."""
    mode = store.settings(con).get("mode", "safe")
    units, cache = [], {}
    for i, (r, old, new) in enumerate(zip(rows, legs, safer)):
        r["use"] = new
        if r["started"]:
            continue
        ev = {**(store.get_event(con, old["event_id"]) or ({},))[0], "event_id": old["event_id"]}
        if not ev.get("home"):
            home, _, away = (old.get("match") or "").partition(" v ")
            ev.update(home=home, away=away)
        bb = str(old.get("sport_id") or "") == "sr:sport:2"
        label = old.get("label") or f'{old.get("market", "")}: {old.get("pick", "")}'
        opts = [supervisor.option(label, ev["home"], ev["away"], bb, old["odds"], old.get("prob"))]
        if new.get("changed"):
            opts.append(supervisor.option(new["label"], ev["home"], ev["away"], bb, new["odds"], new.get("prob")))
        units.append(supervisor.unit(con, f"{old['event_id']}#{i}", ev, opts, cache))
    verdicts, note, state = supervisor.run(con, units, mode, task="audit")
    for u in units:
        i = int(u["id"].rsplit("#", 1)[1]); r = rows[i]; v = verdicts.get(u["id"])
        if state == "off":
            break
        if not v:
            r["ai"] = {"unreviewed": True, "reason": "", "confidence": "", "flag": False, "agrees": False}
            continue
        if v["choice"] is None:
            r["ai"] = {"flag": True, "reason": v["reason"], "confidence": v["confidence"], "agrees": False, "says": "leave out"}
            r["sel"] = None
        else:
            took_new = v["choice"] == 1
            use = safer[i] if took_new else legs[i]
            r["use"] = use
            r["sel"] = _sel_of(use)
            r["ai"] = {"flag": False, "reason": v["reason"], "confidence": v["confidence"], "agrees": True,
                       "says": "take the safer swap" if took_new else "keep it"}
    return note, state


@bp.get("/check/<code>")
def check_code(code):
    con = get_db()
    code = code.upper()
    stored = store.load_legs(con, code)
    if not stored or store.is_made(con, code):
        return redirect(url_for("simple.check"))
    cache = {}
    get_event = lambda eid: (store.get_event(con, eid) or (None,))[0]
    contexts = [review.leg_context(get_event, l, cache) for l in stored]
    legs, _ = review.with_game_odds(zip(stored, contexts))
    safer = review.improve(legs, contexts, swap=True)
    now = now_ms()
    # a game that has started can't be swapped any more
    safer = [new if (old.get("start_ms") or 0) >= now else {**old, "changed": False} for old, new in zip(legs, safer)]
    priced_for = review.priced_lookup(get_event, cache)
    with_chance = [l["prob"] for l in legs if l.get("prob")]
    weakest = min(with_chance) if with_chance else None
    rows = []
    for l, new, c in zip(legs, safer, contexts):
        home, _, away = (l.get("match") or "").partition(" v ")
        bb = str(l.get("sport_id") or "") == "sr:sport:2"
        label = (c.get("info") or {}).get("label") or f'{l["market"]}: {l["pick"]}'
        sel = {"eventId": new["event_id"], "marketId": new.get("market_id"), "specifier": new.get("specifier") or "",
               "outcomeId": new.get("outcome_id")}
        rows.append({"leg": l, "new": new, "say": words.plain_pick(label, home, away, bb),
                     "say_new": words.plain_pick(new["label"], home, away, bb) if new["changed"] else None,
                     "weak": weakest is not None and l.get("prob") == weakest and len(legs) > 1,
                     "started": (l.get("start_ms") or 0) < now,
                     "sel": sel if sel["marketId"] and sel["outcomeId"] else None})
    ai_note, ai_state = _groq_audit(con, rows, legs, safer, now)
    pairs = overlap.find(legs)
    missing = list(dict.fromkeys((l["event_id"], l["match"]) for l, c in zip(stored, contexts)
                                 if c.get("why") == "game not imported"))
    return render_template(
        "simple/check_code.html", code=code, rows=rows, before=review.summarise(legs, priced_for),
        after=review.summarise(safer, priced_for), n_changed=sum(l["changed"] for l in safer),
        missing=snippets.events_snippet(missing) if missing else None, ai_note=ai_note, ai_state=ai_state, pairs=pairs)


def _amount(v):
    try:
        x = float(str(v).replace(",", "").strip())
        return x if 0 <= x < float("inf") else None
    except ValueError:
        return None


@bp.get("/my-results")
def my_results(msgs=()):
    con = get_db()
    groups, waiting = record.summary(con)
    res, manual, periods = store.results(con), store.manual_results(con), store.result_periods(con)
    legs_by_code = store.load_all_legs(con)
    bets = store.bets(con)
    settled = {b["code"]: settle.settle_code(legs_by_code.get(b["code"], []), res, manual, b["code"],
                                             periods_map=periods) for b in bets if legs_by_code.get(b["code"])}
    now = now_ms()
    # once a code is fully settled, keep its payout with the bet, so the record survives deleting the code
    for b in bets:
        s = settled.get(b["code"])
        if b["payout"] is None and s and s["status"] != "pending":
            b["payout"] = round(b["stake"] * s["multiplier"], 2)
            store.set_payout(con, b["id"], b["payout"])
    money = settle.money(bets, settled, legs_by_code, now)
    for s in settled.values():
        for leg in s["legs"]:
            if leg["status"] == "pending" and (leg.get("start_ms") or 0) + settle.AFTER_KICKOFF_MS < now:
                waiting[leg["event_id"]] = leg["match"]
    shown_clv = record.clv_summary(con)
    return render_template(
        "simple/results.html", groups=groups, money=money["total"], month=money["this_month"], bets=money["rows"],
        shown_clv=shown_clv, bands=record.calibration(con), scorecard=record.groq_scorecard(con),
        codes=[c["code"] for c in store.codes(con)], limit=store.settings(con).get("monthly_limit"), msgs=msgs,
        scores=snippets.events_snippet(sorted(waiting.items())[:40]) if waiting else None, n_waiting=len(waiting))


@bp.post("/my-results/bet")
def add_bet():
    con = get_db()
    code = (request.form.get("code") or "").upper()
    stake = _amount(request.form.get("stake"))
    if not code or not stake:
        return my_results(msgs=[(False, "Choose a code and enter the stake.")])
    store.add_bet(con, code, stake)
    msgs = [(True, f"Recorded {stake:g} on {code}.")]
    limit = store.settings(con).get("monthly_limit")
    spent = settle.money(store.bets(con), {}, {}, int(time.time() * 1000))["this_month"]["staked"]
    if limit and spent > limit:
        msgs.append((False, f"This month you've now staked {spent:g}, over your own limit of {limit:g}."))
    return my_results(msgs=msgs)


@bp.post("/my-results/bet/<int:bet_id>")
def edit_bet(bet_id):
    con = get_db()
    if request.form.get("action") == "delete":
        store.delete_bet(con, bet_id)
    else:
        paid = _amount(request.form.get("payout"))
        if paid is not None:
            store.set_payout(con, bet_id, paid)
    return redirect(url_for("simple.my_results"))


@bp.post("/my-results/limit")
def set_limit():
    store.save_settings(get_db(), monthly_limit=_amount(request.form.get("limit")))
    return redirect(url_for("simple.my_results"))
