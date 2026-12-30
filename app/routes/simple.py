"""The everyday pages: Value Singles, Markets, Check a code, Build a slip and My results."""
import datetime
import json
import logging
import math
import re
import threading
import time

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, url_for

from .. import dates, fixtures, store
from ..analysis import codes as review
from ..analysis import review as supervise
from ..analysis import bet_types, choice, disguise, dossier, features, gate, goal_log, guide, llm, outside, overlap, ranking, reasoning, supervisor, record, settle, target, today, words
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
    span = dates.span(date_val)
    if span:
        return dates.window(*span)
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
    modes, key, first = (ranking.MODES, "rank_order", "cost") if today.STRONG else (today.MODES, "order", "safe")
    if today.STRONG:                              # cheapest first; an order saved by an older version no longer counts
        mode = mode if mode in modes else first
    elif mode in modes:
        store.save_settings(con, **{key: mode})
    else:
        mode = store.settings(con).get(key, first)
    span = dates.span(a.get("date"))
    if a.get("from") or a.get("to"):                  # the date range of the filter row
        first, last = dates.day(a.get("from")), dates.day(a.get("to"))
        first, last = first or last, last or first
        span = (min(first, last), max(first, last)) if first else span
    date_val = dates.key(*span) if span else ""
    days = "custom" if date_val else (a.get("days") if a.get("days") in DAYS else "3")
    return sport, mode, days, date_val


def usual_days(con, sport):
    """The days the page shows when none are named: those of the last fetch."""
    if not today.STRONG or request.args.get("days"):
        return ""
    from .bridge import usual_span
    return dates.key(*usual_span(con, sport))


def bet_words(con, event_id, label):
    """A saved bet in everyday words, or its own name when the game is not saved."""
    ev = con.execute("SELECT home, away, sport_id FROM events WHERE event_id=?", (event_id,)).fetchone()
    return words.say(label, ev["home"], ev["away"], None, ev["sport_id"] == "sr:sport:2") if ev and label else label or "a pick"


def _setup(con):
    """What is still missing before the app can work by itself, for the card on top of the page. None when all is done or put off."""
    st, used = store.settings(con), store.settings(con).get("bridge_used")
    key = bool(llm.config(con)["key"])
    if used and (key or st.get("setup_later")):
        return None
    from .bridge import key as bridge_key
    return {"button": bool(used), "key": key, "bookmarklet": snippets.bookmarklet(request.host_url, bridge_key(con))}


@bp.post("/setup")
def setup():
    """The setup card: save the Groq key, or put it off. The key goes to this app's own settings and is never shown again."""
    from .bridge import _from_app
    _from_app()
    con, key_ = get_db(), (request.form.get("groq_key") or "").strip()
    if request.form.get("later"):
        store.save_settings(con, setup_later=True)
    elif key_:
        store.save_settings(con, groq_key=key_, groq_on=True)
        ok, msg = llm.test_connection(con)
        return redirect(url_for("simple.today_page", key="ok" if ok else "bad"))
    return redirect(url_for("simple.today_page"))


def _card(c, basketball, stats_wanted=True):
    """A candidate with its everyday wording."""
    why = words.plain_reasons(c["pros"], c["home"], c["away"])
    watch = words.plain_reasons(c["cons"], c["home"], c["away"])
    if c.get("basis") == "prices only" and not basketball:
        watch = watch + (["Based on SportyBet's odds only, no team stats yet."] if stats_wanted else [])
    if c.get("costly"):
        watch = [f"Expensive: about {-100 * today._ev(c):.0f} lost for every 100 staked over time. Nothing cheaper fits your filters in this game."] + watch
    if (c.get("kelly") or 0) > 0 and today._ev(c) > 0.10:
        watch = ["This edge is bigger than real ones usually are, so our estimate may be wrong. Check the team news first."] + watch
    return {**c, "say": words.say(c["label"], c["home"], c["away"], c, basketball),
            "in_ten": words.in_ten(c["prob"]), "why": why[:2], "watch": watch[:2]}


def _topics(options):
    """Which kinds of stats bear on these bets."""
    out = set()
    for c in options:
        text = f'{c.get("family")} {c["label"]}'.lower()
        out |= {"players"} if c.get("type") == "players" else set()
        out |= {k for k, words_ in (("corners", ("corner",)), ("bookings", ("booking", "card")), ("shots", ("shot",)), ("quarters", ("quarter", "1q", "2q", "3q", "4q")),
                                    ("halves", ("halves", "1h ", "2h ", "half"))) if any(w in text for w in words_)}
    return out


def _player_facts(con, g, c):
    """What the goal log says about the player of this bet."""
    who = re.search(r"([^:]+?)\s*\(([^)]+)\)\s*$", c.get("odesc") or "") or re.search(r"([^:]+?)\s*\(([^)]+)\)", c["label"].split(": ", 1)[-1])
    if not who:
        return None
    from ..analysis import names
    side = max(("home", "away"), key=lambda s: names.alike(who.group(2), g[s]))
    if names.alike(who.group(2), g[side]) < 0.6:
        return None
    try:
        t = (features.sportradar_match_context(con, g["home"], g["away"], sport_id="sr:sport:1", event_id=g["event_id"]) or {}).get(side) or {}
    except Exception:
        return None
    return goal_log.about(con, t["team_id"], t.get("top_scorers"), who.group(1)) if t.get("team_id") else None


def _facts(con, g, short, basketball):
    """The sheet of one game, all the AI knows: the bets it may choose from and what each means, how they hang together, what the odds say
    about the game, and the stats that bear on these bets."""
    options, sid = [], "sr:sport:2" if basketball else "sr:sport:1"
    for c in short:
        back = c.get("push") or 0
        o = {"bet": words.say(c["label"], c["home"], c["away"], c, basketball), "label": c["label"], "odds": round(c["odds"], 2), "chance_pct": round(100 * c["prob"], 1),
             "cost": round(100 * (1 - c["odds"] * c["prob"] - back), 1)}
        if c.get("type"):
            o["type"] = bet_types.NAMES[c["type"]]
        if c.get("outside"):
            o["outside_pays_pct"] = c["outside"]["gap"]
        if c.get("type") == "players" and not basketball:
            about = _player_facts(con, g, c)
            if about:
                o["player"] = about
        when = guide.wins_when(con, c, c["home"], c["away"], basketball)[0]
        if when and when != o["bet"]:
            o["wins_when"] = when
        if back:
            o["stake_back_pct"] = round(100 * back, 1)
        if c.get("move") and abs(c["move"]) >= 3:
            o["odds_moved_pct"] = round(c["move"], 1)
        options.append(o)
    stats = dossier.build(con, g["home"], g["away"], sid, g["event_id"], want=_topics(short), start_ms=g.get("start_ms"))
    sheet = {"id": g["event_id"], "match": f'{g["home"]} v {g["away"]}', "tournament": g.get("tournament"), "kickoff": g.get("start_ms"),
             "odds_say": dossier.picture(con, g["event_id"], sid), "stats": stats, "options": options,
             "together": guide.relations(short) if not basketball and len(short) > 1 else None}
    return {k: v for k, v in sheet.items() if v}


def _varied(plan, verdicts, ai_on):
    """The bet each decided game shows, in the order of the plan, after the page was made varied (bet_types.spread). Undecided games and ones left
    out are not in it."""
    pairs = []
    for g, opts in plan:
        ai = verdicts.get(g["event_id"])
        if ai_on and not ai or ai and ai["choice"] is None:
            continue
        near = lambda c: c["cost"] <= opts[0]["cost"] + ranking.DEARER
        if ai:
            pairs.append((opts[ai["choice"]], [opts[ai["second"]]] if ai.get("second") is not None and near(opts[ai["second"]]) else []))
        else:
            pairs.append((opts[0], [c for c in opts[1:] if near(c)]))
    return bet_types.spread(pairs, len(plan))


HOLD = 2.0              # a decided game keeps its place while its best price is at most this much per 100 dearer than the page's last one


def _steady(plan_all, games, kept, f, n):
    """The first n games of the plan, but a game the AI decided lately keeps its place and its bet while the odds moved little. Without this, every small
    move of the odds would bring other games and other bets, and pay for all of them again."""
    if not kept or len(plan_all) == 0:
        return plan_all[:n]
    cands, held, rest = {g["event_id"]: c for g, c in games}, [], []
    cut = plan_all[min(n, len(plan_all)) - 1][1][0]["cost"] + HOLD
    for g, opts in plan_all:
        k = kept.get(g["event_id"])
        c = next((c for c in cands.get(g["event_id"]) or [] if c["label"] == k["label"]), None) if k else None
        if c and opts[0]["cost"] <= cut and abs(c["odds"] / k["odds"] - 1) <= supervise.SAME_ODDS and choice.fits(c, f):
            held.append((g, opts if any(o["label"] == c["label"] for o in opts) else [*opts, c]))
        else:
            rest.append((g, opts))
    return (held + rest)[:n]


def decide(con, sport, mode, games, f, ask):
    """(plan, games left over, sheets, verdicts, note). ask(sheets) gives ({game id: verdict}, note). Where the AI leaves games out, the next
    best priced ones take their place, so the page keeps its number of picks."""
    asked, verdicts, note = {}, {}, None
    want = f.get("show") or ranking.SHOWN
    slot = f"{f.get('lo') or 0:g}-{f.get('hi') or 0:g}-{f.get('minp') or 0:g}-{','.join(f.get('mids') or [])}"          # decisions are held for each filter on its own
    extra, kept = 0, supervise.kept_bets(con, [g["event_id"] for g, _ in games], mode, slot) if today.STRONG and not f.get("goal") else {}
    while True:
        if kept:
            whole, _ = choice.plan(games, mode, {**f, "show": len(games)})
            plan = _steady(whole, games, kept, f, want + extra)
            more = len(whole) - len(plan)
        else:
            plan, more = choice.plan(games, mode, {**f, "show": want + extra})
        fresh = [(g, opts) for g, opts in plan if g["event_id"] not in asked]
        if today.STRONG and fresh:
            moved = store.steam_map(con, [g["event_id"] for g, _ in fresh])
            for g, opts in fresh:
                for c in opts:
                    c["move"] = moved.get((g["event_id"], c["label"]))
        new = [{**_facts(con, g, opts, sport == "bb"), "slot": slot} for g, opts in fresh]
        asked.update((x["id"], x) for x in new)
        if new:
            got, n = ask(new)
            verdicts.update(got)
            note = n or note
        out = sum(1 for g, _ in plan if (verdicts.get(g["event_id"]) or {"choice": 0})["choice"] is None)
        if not new or not more or out <= extra or extra >= MAX_SPARE:
            return plan, more, [asked[g["event_id"]] for g, _ in plan], verdicts, note
        extra = min(out, MAX_SPARE)


MAX_SPARE = 10          # games looked at in place of ones the AI left out, at most
MAX_LISTED = 200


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


def old_singles(sport):
    """The address of the Picks page with the filters of an old Value Singles link."""
    a = request.args
    q = {k: a.getlist(k) if k == "tid" else a.get(k) for k in ("fam", "zone", "dir", "tid", "minp") if a.get(k)}
    q.update({new: a.get(old) for old, new in (("mino", "lo"), ("maxo", "hi")) if a.get(old)})
    if q.get("dir") == "no_extreme_under":
        q["dir"] = "no_unders"
    return redirect(url_for("simple.today_page", sport=sport, **q))


def filters_for(con, sport, args=None):
    """The filters for one sport: from the address when it names any, else the last ones used."""
    from werkzeug.datastructures import MultiDict
    return {**choice.parse(args if args is not None else MultiDict(), choice.saved(store.settings(con), sport), sport), "show": how_many(con, sport)}


HOW_MANY = (10, 20, 40, 60, 100)


def how_many(con, slot):
    """How many games the AI looks at for this page: what the person chose, 20 at first (Groq's free day covers about 130)."""
    return int((store.settings(con).get("how_many") or {}).get(slot) or 0)


def find(con, sport, start_ms, end_ms, f):
    """Every game with its priced bets for one set of filters. In a Markets search each bet is already the best paid copy of itself."""
    types = False
    if today.STRONG and not f["mids"]:
        lo, hi = choice._odds(f)
        types = {"lo": lo, "hi": hi, "minp": f["minp"]}
    games = today.games_with_candidates(con, sport, start_ms, end_ms, None if today.STRONG else today.settled_calibration(con),
                                        families=choice.FAMILIES[sport], tids=f["tid"], mids=f["mids"], types=types)
    return ranking.swap_copies(con, games, f) if f["mids"] else games


@bp.get("/markets")
def markets_page():
    """Every kind of market SportyBet offers on the fetched games. Tick some, and the system finds the best priced bet in them for each game."""
    return today_page(markets=True)


@bp.get("/quick")
def today_page(markets=False):
    """Picks: one page. Get the games, choose the leagues, then the best priced picks inside the person's filters, each one chosen by the AI
    from the best priced bets of its game."""
    con = get_db()
    sport, mode, _, date_val = _choices(con)
    date_val = date_val or usual_days(con, sport)
    slot = f"{sport}_markets" if markets else sport            # the Markets page remembers its own filters
    f = choice.parse(request.args, choice.saved(store.settings(con), slot), sport, choice.MARKET_DEFAULTS if markets else None)
    f = {**f, "fam": ""} if markets else {**f, "mids": []}
    if f["days"] not in DAYS:
        f["days"] = "3"
    if "f" in request.args and f["show"] in HOW_MANY:
        store.save_settings(con, how_many={**(store.settings(con).get("how_many") or {}), slot: f["show"]})
    f["show"] = f["show"] or how_many(con, slot)
    if "f" in request.args:                       # the form was sent: remember it for next time
        kept = dict(store.settings(con).get("picks_filters") or {})
        kept[slot] = {**f, "show": 0}
        store.save_settings(con, picks_filters=kept)
    days = "custom" if date_val else f["days"]
    start_ms, end_ms = _window(days, date_val)
    now = now_ms()
    kinds, n_kind_games = ranking.kinds(con, sport, max(start_ms, now), end_ms, f["tid"]) if markets else ([], 0)
    games = find(con, sport, max(start_ms, now), end_ms, f) if not markets or f["mids"] else []
    flow = _flow(con, sport, now)
    held = {}
    for g, _ in games:
        for k, n in (g.get("held") or {}).items():
            held[k] = held.get(k, 0) + n
    ready = sum(1 for g, _ in games if not g.get("waiting_stats"))
    ai_on, reviewing, job = llm.active(con), False, None
    here = bool(current_app.config.get("TESTING"))              # tests review inside the page; the app does it in the background
    ask = (lambda sheets: ({}, None)) if not ai_on else (lambda sheets: supervise.complete(con, sheets, mode)) if here else (
        lambda sheets: (supervise.saved(con, sheets, mode), None))
    plan, more, facts, verdicts, ai_note = decide(con, sport, mode, games, f, ask)
    if ai_on and not here and any(x["id"] not in verdicts for x in facts):
        from . import activity as reviews
        job = {"sport": sport, "mode": mode, "start": max(start_ms, now), "end": end_ms, "f": f}
        reviewing = reviews.request_review(current_app._get_current_object(), [job])
        ai_note = None if reviewing else reviews.why_undecided(job)
    try:
        store.save_settings(con, last_cover=[sum(1 for x in facts if (x.get("stats") or {}).get("found")), len(facts)])
    except Exception:
        pass                                     # only feeds the Activity panel
    cards, chosen, approved, saved, passed, undecided = [], [], [], [], [], []
    outside_on = outside.active(con)
    spread_out = _varied(plan, verdicts, ai_on)
    for g, opts in plan:
        ai, first = verdicts.get(g["event_id"]), opts[0]
        if ai_on and not ai:                      # no supervisor has decided this game, so it is not a pick
            undecided.append(f'{g["home"]} v {g["away"]}')
            continue
        if ai and ai["choice"] is None:
            passed.append({"match": f'{g["home"]} v {g["away"]}', "reason": ai["reason"]})
            continue
        best = spread_out.pop(0)
        note = None
        if ai:
            note = {"reason": ai["reason"], "confidence": ai["confidence"], "agrees": best["label"] == first["label"], "by": ai.get("by") or "Groq"}
            if best.get("second"):
                note["reason"] = "The AI's second choice for this game, because the page already holds enough bets of the same type."
                note["agrees"] = best["label"] == first["label"]
            if best["label"] != first["label"]:
                note["was"] = f'{words.say(first["label"], first["home"], first["away"], first, sport == "bb")} at {first["odds"]:.2f}'
        chosen.append(best)
        if ai:
            approved.append((best.get("sel"), best["odds"]))
        saved.append(g.get("saved_at") or 0)
        meaning, own = guide.wins_when(con, best, best["home"], best["away"], sport == "bb")
        cards.append({**_card(best, sport == "bb", flow["need_stats"]), "means": None if own else meaning, "tournament": g.get("tournament"), "ai": note, "n_options": len(opts), "type_name": bet_types.NAMES.get(best.get("type")),
                      "outside_says": outside.in_words(best.get("outside")) if outside_on and today.STRONG else None, "outside_rank": outside.rank(best),
                      "nostats": g.get("stats") not in (None, "found"), "worth": (best.get("kelly") or 0) > 0})
    if approved:
        supervisor.remember_approved(con, approved)
    step = request.args.get("step")
    known = {x["eid"]: (x["state"], x["words"]) for x in flow["games"]}       # the next 3 days, judged the way the picks are
    board = fixtures.board(con, "sr:sport:2" if sport == "bb" else "sr:sport:1", now,
                           stats_of=lambda g: known.get(g["event_id"]) or today.stats_state(con, g))
    unstatted = [c["event_id"] for c in cards if c["nostats"] and today.stats_state(con, c)[0] != "none"][:30] if today.STRONG else []
    step = int(step) if step in ("1", "2", "3") else (1 if not board["n"] else 2 if not board["saved"] else 2 if flow["need_stats"] and not (flow["ready"] or cards or passed or undecided) else 3)
    if step == 2 and not board["n"]:
        step = 1
    first = datetime.datetime.now(datetime.timezone.utc).date()
    span = dates.span(date_val) or (first, first + datetime.timedelta(days=2))
    combo = None
    if f["goal"] and cards:                       # the likeliest set of these picks that reaches the total odds asked for
        got = target.best_for_odds([[c] for c in cards if not c["push"]], f["goal"])
        if got:
            for c in got:
                c["ticked"] = True
            combo = target.totals(got)
            keeps = math.prod(c["adjusted"] * c["odds"] for c in got)
            combo.update(prob=math.prod(c["adjusted"] for c in got), cost=100 * (1 - keeps),
                         single=100 * (1 - sum(c["adjusted"] * c["odds"] for c in got) / len(got)))
    if mode == "safe" or today.STRONG and mode == "cost":            # the chance leads, after the outside price: a bet that pays too little goes last
        cards.sort(key=lambda c: (c["outside_rank"] if outside_on else 0, -(c["adjusted"] or c["prob"])))
    summary = {"picks": len(cards), "worth": sum(c["worth"] for c in cards), "left_out": len(passed),
               "agreed": sum(1 for c in cards if c["ai"] and c["ai"].get("agrees")),
               "swapped": sum(1 for c in cards if c["ai"] and c["ai"].get("was")),
               "both": sum(1 for v in verdicts.values() if " and " in (v.get("by") or "")), "reviewed": len(verdicts)}
    record.remember(con, [c for c in chosen if today.STRONG or c.get("family") in choice.SETTLED], sport, now)
    shown = [(c["event_id"], c["match"]) for c in cards][:40]
    soon = record.closing_soon(con, now)
    return render_template(
        "simple/picks.html", odds_note=choice.note(request.args, f) if today.STRONG and "f" in request.args else None, job_id=reviews.job_id(job) if reviewing else None, how_many=f["show"] or ranking.SHOWN, counts=HOW_MANY, outside_on=outside_on, backed=sum(1 for c in cards if c["outside_rank"] == 0), setup=_setup(con), key_said=request.args.get("key"), cards=cards, unstatted=unstatted, strong=today.STRONG, markets_page=markets, kinds=kinds, n_kind_games=n_kind_games,
        n_checked=ready, more_show=min(ranking.MAX_SHOWN, (f["show"] or ranking.SHOWN) + ranking.SHOWN),
        date_show=dates.show(date_val), from_day=dates.show(span[0].isoformat()), to_day=dates.show(span[1].isoformat()), sport=sport, mode=mode, days=days, date_val=date_val, 
        flow=flow, board=board, step=step, f=f, wins=list(choice.WINS), f_base=choice.parse({}, None, sport, choice.MARKET_DEFAULTS if markets else None), combo=combo, more=more,
        cover_n=ready, passed=passed, undecided=undecided, reviewing=reviewing, summary=summary, ai_note=ai_note, ai_on=ai_on, n_games=len(games),
        refused=choice.refused(games, f) if not cards and not passed and not undecided else (0, None), n_empty=ready - len(plan) - more, proof=record.proof(con), closing=snippets.events_snippet(soon) if soon else None, n_closing=len(soon),
        oldest=min(saved) if saved else None, held=gate.held_text(held), refresh=snippets.events_snippet(shown) if shown else None)


CHANCE_FLOORS = (0.90, 0.80, 0.70)      # "each pick wins at least": what Win chance first can ask for
MAX_PICKS = 8


MOST_PICKS = 8           # ways with more picks are only tried when fewer cannot reach the odds


def _reach(pool, goal, picks):
    """([{n, prob, odds}] for every number of picks that reaches the total odds, the picks of the way asked for or else of the likeliest one)."""
    found = {n: got for n, got in target.best_by_legs(pool, goal, MOST_PICKS)}
    if not found:
        got = target.best_for_odds(pool, goal)
        found = {len(got): got} if got else {}
    ways = [{"n": n, **target.totals(got)} for n, got in sorted(found.items())]
    if not ways:
        return [], []
    return ways, found[picks if picks in found else max(ways, key=lambda w: w["prob"])["n"]]


def parlay():
    """The person writes total odds; the system finds games and bets of any type that reach them with the best chance. The AI may leave a pick out, and then the
    next best way is found without that game."""
    con, a = get_db(), request.args
    sport = a.get("sport") if a.get("sport") in ("fb", "bb") else "both"
    minp = min(choice.WINS, key=lambda w: abs(w - (num(a, "minp", 60) or 60)))
    goal, picks = num(a, "odds", None), int(num(a, "picks", 0) or 0)
    usual = dates.span(usual_days(con, "fb" if sport == "both" else sport))
    first, last = dates.day(a.get("from")) or usual[0], dates.day(a.get("to")) or usual[1]
    wrong = "The first date is after the last one." if last < first else "Total odds must be over 1." if a.get("odds") and (not goal or goal <= 1) else None
    asked, now = bool(goal) and not wrong, now_ms()
    legs, ways, total, dropped, ai_note, n_games = [], [], None, [], None, 0
    if asked:
        goal = min(goal, 10000.0)
        start, end = dates.window(first, last)
        pool, bb_of, low = [], {}, 1.10 if minp < 90 else 1.01          # a bet that wins 9 times in 10 pays about 1.10 at most
        for s in (("fb", "bb") if sport == "both" else (sport,)):
            f = {**choice.parse({}, None, s), "lo": low, "hi": 1000.0, "minp": minp}
            for g, cands in find(con, s, max(start, now), end, f):
                n_games += 1
                good = [c for c in cands if not c["push"] and c["odds"] >= low and c["prob"] * 100 >= minp and c["cost"] <= bet_types.CEILING]
                if good:
                    bb_of[g["event_id"]] = s == "bb"
                    pool.append(good)
        for turn in range(3):
            ways, got = _reach(pool, goal, picks)
            facts = [_facts(con, c, [c], bb_of[c["event_id"]]) for c in got]
            verdicts, ai_note = llm.judge(con, facts, "cost", task="slip")
            out = {e for e, v in verdicts.items() if v["choice"] is None}
            if not out or turn == 2:
                break
            dropped += [c["match"] for c in got if c["event_id"] in out]
            pool = [p for p in pool if p[0]["event_id"] not in out]
        outside_on = outside.active(con)
        for c in sorted(got, key=lambda c: c["start_ms"] or 0):
            leg = {**_card(c, bb_of[c["event_id"]]), "type_name": bet_types.NAMES.get(c.get("type")), "outside_says": outside.in_words(c.get("outside")) if outside_on else None,
                   "outside_rank": outside.rank(c)}
            v = verdicts.get(c["event_id"])
            if v:
                leg["ai"] = {"reason": v["reason"], "confidence": v["confidence"], "agrees": v["choice"] is not None, "flag": v["choice"] is None}
                if v["choice"] is not None:
                    supervisor.remember_approved(con, [(leg.get("sel"), leg["odds"])])
            elif llm.active(con):
                leg["ai"] = {"unreviewed": True, "reason": "", "confidence": "", "agrees": False, "flag": False}
            legs.append(leg)
        total = target.totals(got)
        for s in ("fb", "bb"):
            record.remember(con, [c for c in got if bb_of[c["event_id"]] == (s == "bb")], s, now)
    n_saved = con.execute("SELECT COUNT(*) AS n FROM events WHERE full_at IS NOT NULL AND start_ms>?", (now,)).fetchone()["n"]
    return render_template("simple/parlay.html", legs=legs, ways=ways, total=total, goal=goal, sport=sport, minp=minp, wins=list(choice.WINS), asked=asked, wrong=wrong, dropped=dropped,
                           n_games=n_games, n_saved=n_saved, ai_note=ai_note, from_day=dates.show(first.isoformat()), to_day=dates.show(last.isoformat()))


@bp.route("/build")
def build():
    if today.STRONG:
        return parlay()
    con = get_db()
    _, mode, days, date_val = _choices(con)
    mode = "safe" if mode in ("value", "cost") else mode          # a slip of several picks is built by chance or by odds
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
        verdicts, ai_note = llm.judge(con, facts, mode, task="slip")
        for leg in legs:
            v = verdicts.get(leg["event_id"])
            if v:
                leg["ai"] = {"reason": v["reason"], "confidence": v["confidence"], "agrees": v["choice"] is not None,
                             "flag": v["choice"] is None}
                if v["choice"] is not None:
                    supervisor.remember_approved(con, [(leg.get("sel"), leg["odds"])])
            elif llm.active(con):
                leg["ai"] = {"unreviewed": True, "reason": "", "confidence": "", "agrees": False, "flag": False}
    return render_template("simple/build.html", legs=legs, total=total, goal=goal, sport=sport, mode=mode, by=by,
                           want=want, minp=minp, floors=CHANCE_FLOORS, ladder=ladder, short=short,
                           asked=asked, days=days, date_val=date_val, day_names=DAYS, modes={k: v for k, v in today.MODES.items() if k in ("safe", "pays")}, n_games=n_games,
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
    kept, notes = disguise.weigh(con, sels, store.settings(con).get("order", "safe"))
    return jsonify(kept=len(kept), notes=[n["why"] for n in notes])


@bp.post("/make")
def make():
    """The same as making a code anywhere else in the app."""
    from .codes import make as make_code
    return make_code()


def _sel_of(leg):
    sel = {"eventId": leg["event_id"], "marketId": leg.get("market_id"), "specifier": leg.get("specifier") or "",
           "outcomeId": leg.get("outcome_id")}
    return sel if sel["marketId"] and sel["outcomeId"] else None


def _groq_audit(con, rows, legs, safer, now):
    """Groq decides last on each leg of a pulled code: keep it, take the safer swap, or leave it out.
    The audit and the surgeon propose; Groq chooses. Sets row['ai'], row['sel'] and row['use']."""
    mode = store.settings(con).get("order", "safe")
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
        opts = [supervisor.option(label, ev["home"], ev["away"], bb, old["odds"], old.get("prob"), 0.0, con, {"mid": old.get("market_id"), "spec": old.get("specifier"), "odesc": old.get("pick")})]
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
    for r in rows:                                # the same bet under another name that pays more: nothing to decide, so it is simply taken
        swapped = r["new"]["changed"] and (r.get("ai") or {}).get("says") == "take the safer swap"
        b = ranking.better_copy(con, r["sel"] if swapped else _sel_of(r["leg"]) or r["sel"]) if r["sel"] and not r["started"] else None
        if b:
            if not swapped:
                r["say_new"] = None               # his own bet stays, better paid
            home, _, away = (r["leg"].get("match") or "").partition(" v ")
            r["sel"], r["twin"] = b["sel"], b
            r["use"] = {**(r.get("use") or r["new"]), "odds": b["odds"], "prob": b["prob"]}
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


def _fill_counts(con):
    """Corners and cards of finished games, fetched in the background when a kept bet waits for them."""
    from ..analysis import counts
    if current_app.config.get("TESTING") or not counts.wanted(con):
        return
    path = current_app.config["DB_PATH"]

    def work():
        from ..db import connect
        own = connect(path)
        try:
            counts.refresh(own)
        except Exception:
            logging.getLogger("codematch").exception("Corners and cards could not be fetched")
        finally:
            own.close()
    threading.Thread(target=work, daemon=True).start()


@bp.get("/my-results")
def my_results():
    con = get_db()
    msgs = _said(con)
    _fill_counts(con)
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
        "simple/results.html", days=record.picks(con, now), groups=groups, money=money["total"], month=money["this_month"], bets=money["rows"],
        shown_clv=shown_clv, bands=record.calibration(con), scorecard=record.groq_scorecard(con), by_type=record.by_type(con), gaps=outside.summary(con), outside_on=outside.active(con),
        codes=[c["code"] for c in store.codes(con)], limit=store.settings(con).get("monthly_limit"), msgs=msgs,
        scores=snippets.events_snippet(sorted(waiting.items())[:40]) if waiting else None, n_waiting=len(waiting))


@bp.post("/my-results/bet")
def add_bet():
    con = get_db()
    code = (request.form.get("code") or "").upper()
    stake = _amount(request.form.get("stake"))
    if not code or not stake:
        return redirect(url_for("simple.my_results", said="missing"))
    store.add_bet(con, code, stake)
    return redirect(url_for("simple.my_results", said="bet", code=code))      # a refresh of the page must not record it twice


def _said(con):
    """What to say after a button on this page, read from the address, so the page can be opened again without pressing it again."""
    said = request.args.get("said")
    if said == "missing":
        return [(False, "Choose a code and enter the stake.")]
    if said != "bet":
        return []
    bet = next((b for b in store.bets(con) if b["code"] == request.args.get("code")), None)
    if not bet:
        return []
    code, stake = bet["code"], bet["stake"]
    msgs = [(True, f"Recorded {stake:g} on {code}.")]
    limit = store.settings(con).get("monthly_limit")
    spent = settle.money(store.bets(con), {}, {}, int(time.time() * 1000))["this_month"]["staked"]
    if limit and spent > limit:
        msgs.append((False, f"This month you've now staked {spent:g}, over your own limit of {limit:g}."))
    return msgs


@bp.post("/my-results/mark")
def mark_pick():
    """Won or lost, from the person, for a pick no score can settle."""
    f = request.form
    record.mark(get_db(), f.get("event") or "", f.get("label") or "", f.get("status"))
    return redirect(url_for("simple.my_results") + "#picks")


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
