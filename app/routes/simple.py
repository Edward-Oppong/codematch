"""The everyday pages: Value Singles, Markets, Check a code, Build a slip and My results."""
import datetime
import json
import logging
import math
import re
import threading
import time

from werkzeug.datastructures import MultiDict
from flask import Blueprint, current_app, jsonify, redirect, render_template, request, url_for

from .. import dates, fixtures, store
from ..analysis import codes as review
from ..analysis import review as supervise
from ..analysis import check as code_results
from ..analysis import bet_types, choice, disguise, dossier, features, gate, goal_log, guide, league, llm, outside, overlap, ranking, reasoning, supervisor, record, settle, target, today, words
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


def _best(con):
    """The leagues the system chose at the last "Get the best games", while that is less than half a day ago."""
    got = store.settings(con).get("best_leagues") or {}
    return got if got.get("rows") and now_ms() / 1000 - got["ts"] < 43200 else None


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
             "league": league.about(con, g["event_id"], sid), "odds_say": dossier.picture(con, g["event_id"], sid), "stats": stats, "options": options,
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


def _steady(plan, games, kept, f):
    """The plan, with the bet the AI chose lately back on the list of its game while its odds moved little. Without this, every small move of the odds would
    bring other bets, and pay for all of them again."""
    cands, out = {g["event_id"]: c for g, c in games}, []
    for g, opts in plan:
        k = kept.get(g["event_id"])
        c = next((c for c in cands.get(g["event_id"]) or [] if c["label"] == k["label"]), None) if k else None
        if c and abs(c["odds"] / k["odds"] - 1) <= supervise.SAME_ODDS and choice.fits(c, f) and all(o["label"] != c["label"] for o in opts):
            opts = [*opts, c]
        out.append((g, opts))
    return out


def slot_of(f):
    """The name of a set of filters. Decisions are held for each of them on its own."""
    return f"{f.get('lo') or 0:g}-{f.get('hi') or 0:g}-{f.get('minp') or 0:g}-{','.join(f.get('mids') or [])}" + ("-each" if f.get("each") else "")


def _wish(f):
    """What the person asked for himself, for the sheet of the AI."""
    if not f.get("own"):
        return None
    odds = f"odds of about {f['at']:g}" if f.get("at") else f"odds from {f['lo']:g}" + (f" to {f['hi']:g}" if f["hi"] < 1000 else "")
    return f"{odds}, winning at least {f['minp']:g} times in 100"


def decide(con, sport, mode, games, f, ask):
    """(plan, games too dear to look at, sheets, verdicts, note). ask(sheets) gives ({game id: verdict}, note). Every game with a good bet goes to the AI: no number
    to reach, none to stop at (Eddie, 30 Dec 2026)."""
    slot = slot_of(f)
    kept = supervise.kept_bets(con, [g["event_id"] for g, _ in games], mode, slot) if today.STRONG and not f.get("goal") else {}
    plan, dear = choice.plan(games, mode, {**f, "good": not f.get("own"), "show": 0})
    if kept and not f.get("each"):
        plan = _steady(plan, games, kept, f)
    if today.STRONG and plan:
        moved = store.steam_map(con, [g["event_id"] for g, _ in plan])
        for g, opts in plan:
            for c in opts:
                c["move"] = moved.get((g["event_id"], c["label"]))
    wish = _wish(f)
    sheets = [{**_facts(con, g, opts, sport == "bb"), "slot": slot, **({"asked_for": wish} if wish else {})} for g, opts in plan]
    verdicts, note = ask(sheets) if sheets else ({}, None)
    return plan, dear, sheets, verdicts, note


MAX_LISTED = 200
A_MINUTE = 5            # games the AI decides in a minute on Groq's free limit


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
    return {**choice.parse(args if args is not None else MultiDict(), choice.saved(store.settings(con), sport), sport)}


def find(con, sport, start_ms, end_ms, f):
    """Every game with its priced bets for one set of filters. In a Markets search each bet is already the best paid copy of itself."""
    types = False
    if today.STRONG and not f["mids"]:
        lo, hi = choice._odds(f)
        types = {"lo": lo, "hi": hi, "minp": f["minp"]}
    games = today.games_with_candidates(con, sport, start_ms, end_ms, None if today.STRONG else today.settled_calibration(con),
                                        families=choice.FAMILIES[sport], tids=f["tid"], mids=f["mids"], types=types)
    return ranking.swap_copies(con, games, f) if f["mids"] else games


def soon_window(value, now):
    """(start, end) of the "Next 3 hours" list that was fetched at this time (seconds), or None when it is over or no such list."""
    try:
        at = int(value or 0) * 1000
    except ValueError:
        return None
    end = at + fixtures.SOON_H * 3600000
    return (now + fixtures.SOON_GAP, end) if at and now - fixtures.SOON_H * 3600000 < at <= now + 60000 and now + fixtures.SOON_GAP < end else None


PAGE_SIZE = 50                # picks on one tab of the list
GONE = {"leagues.index": "fb", "basketball.index": "bb", "games.index": "fb", "games.steam": "fb", "basketball.games": "bb", "basketball.steam": "bb"}


@bp.before_app_request
def one_list():
    """The Leagues and Games pages showed the same games again, by older rules and without the AI (Eddie, 31 Dec 2026). Their old addresses lead to the picks."""
    if today.STRONG and request.method == "GET" and request.endpoint in GONE and request.args.get("mode") != "screen":
        return redirect(url_for("simple.today_page", sport=GONE[request.endpoint]))
    return None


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
    slot = f"{sport}_markets" if markets else sport            # (older tests: the Markets page remembers its own filters)
    base = choice.MARKET_DEFAULTS if markets and (request.args.get("mids") or not today.STRONG) else None
    f = choice.parse(request.args, choice.saved(store.settings(con), slot), sport, base)
    f = {**f, "fam": ""} if markets else {**f, "mids": []}
    if markets and today.STRONG and not f["mids"]:
        f["each"] = True                                   # nothing ticked: the best bet of every type
    if f["days"] not in DAYS:
        f["days"] = "3"
    f["show"] = 0
    if "f" in request.args and not today.STRONG:                       # the form was sent: remember it for next time
        kept = dict(store.settings(con).get("picks_filters") or {})
        kept[slot] = f
        store.save_settings(con, picks_filters=kept)
    days = "custom" if date_val else f["days"]
    start_ms, end_ms = _window(days, date_val)
    now = now_ms()
    soon_at = soon_window(request.args.get("soon"), now) if not markets else None
    if soon_at:
        start_ms, end_ms = soon_at
    kinds, n_kind_games = ranking.kinds(con, sport, max(start_ms, now), end_ms, f["tid"]) if markets else ([], 0)
    games = find(con, sport, max(start_ms, now), end_ms, f) if not markets or f["mids"] or f.get("each") else []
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
    plan, dear, facts, verdicts, ai_note = decide(con, sport, mode, games, f, ask)
    if ai_on and not here and any(x["id"] not in verdicts for x in facts):
        from . import activity as reviews
        job = {"sport": sport, "mode": mode, "start": max(start_ms, now), "end": end_ms, "f": f}
        reviewing = reviews.offer(job) or reviews.request_review(current_app._get_current_object(), [job])
        ai_note = None if reviewing else reviews.why_undecided(job)
    try:
        store.save_settings(con, last_cover=[sum(1 for x in facts if (x.get("stats") or {}).get("found")), len(facts)])
    except Exception:
        pass                                     # only feeds the Activity panel
    cards, chosen, approved, saved, passed, undecided = [], [], [], [], [], []
    outside_on = outside.active(con)
    spread_out = _varied(plan, verdicts, ai_on) if not f.get("each") else [(opts[verdicts[g["event_id"]]["choice"]] if g["event_id"] in verdicts else opts[0]) for g, opts in plan
                                                                                   if (g["event_id"] in verdicts or not ai_on) and (verdicts.get(g["event_id"]) or {"choice": 0})["choice"] is not None]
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
            note = {"reason": ai["reason"], "confidence": ai["confidence"], "agrees": best["label"] == first["label"], "by": ai.get("by") or "Groq", "unusable": bool(ai.get("stood_in"))}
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
                      "nostats": g.get("stats") not in (None, "found"), "expensive": today.STRONG and best["cost"] > bet_types.CEILING, "worth": (best.get("kelly") or 0) > 0})
    if approved:
        supervisor.remember_approved(con, approved)
    step = request.args.get("step")
    known = {x["eid"]: (x["state"], x["words"]) for x in flow["games"]}       # the next 3 days, judged the way the picks are
    board = fixtures.board(con, "sr:sport:2" if sport == "bb" else "sr:sport:1", now,
                           stats_of=lambda g: known.get(g["event_id"]) or today.stats_state(con, g))
    unstatted = [c["event_id"] for c in cards if c["nostats"] and today.stats_state(con, c)[0] != "none"][:60] if today.STRONG else []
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
    if mode == "safe" or today.STRONG and mode == "cost":            # the chance on the card leads, over the whole list, so the first 50 are the likeliest 50 (Eddie, 2 Jan 2027)
        cards.sort(key=lambda c: (-c["prob"], c["outside_rank"] if outside_on else 0))
    summary = {"picks": len(cards), "worth": sum(c["worth"] for c in cards), "left_out": len(passed),
               "agreed": sum(1 for c in cards if c["ai"] and c["ai"].get("agrees")),
               "swapped": sum(1 for c in cards if c["ai"] and c["ai"].get("was")),
               "both": sum(1 for v in verdicts.values() if " and " in (v.get("by") or "")), "reviewed": len(verdicts)}
    record.remember(con, [c for c in chosen if today.STRONG or c.get("family") in choice.SETTLED], sport, now, own=bool(f.get("own") or f["mids"]))
    shown = [(c["event_id"], c["match"]) for c in cards]
    return render_template(
        "simple/picks.html", best=_best(con), said=choice.said(request.args, f) if today.STRONG else None, soon=request.args.get("soon") if soon_at else None, soon_end=soon_at and soon_at[1], page_size=PAGE_SIZE, price_good=fixtures.GOOD, price_fair=fixtures.FAIR, odds_note=choice.note(request.args, f) if today.STRONG and "f" in request.args else None, job_id=reviews.job_id(job) if job else None, outside_on=outside_on, backed=sum(1 for c in cards if c["outside_rank"] == 0), setup=_setup(con), key_said=request.args.get("key"), cards=cards, unstatted=unstatted, strong=today.STRONG, markets_page=markets, kinds=kinds, n_kind_games=n_kind_games,
        n_checked=ready, n_good=len(plan), n_none=0 if f.get("each") else max(0, len(games) - len(plan)), minutes=max(1, round(len(undecided) / A_MINUTE)),
        date_show=dates.show(date_val), from_day=dates.show(span[0].isoformat()), to_day=dates.show(span[1].isoformat()), sport=sport, mode=mode, days=days, date_val=date_val, 
        flow=flow, board=board, step=step, f=f, wins=list(choice.WINS), f_base=choice.parse({}, None, sport, base), combo=combo, dear=dear, ceiling=bet_types.CEILING,
        cover_n=ready, passed=passed, undecided=undecided, reviewing=reviewing, summary=summary, ai_note=ai_note, ai_on=ai_on, n_games=len(games),
        refused=choice.refused(games, f) if not cards and not passed and not undecided else (0, None), proof=record.proof(con),
        oldest=min(saved) if saved else None, held=gate.held_text(held), refresh=snippets.events_snippet(shown) if shown else None)


CHANCE_FLOORS = (0.90, 0.80, 0.70)      # "each pick wins at least": what Win chance first can ask for
MAX_PICKS = 8


MOST_PICKS = 8           # ways with more picks are only tried when fewer cannot reach the odds


CODE_PICKS = 50          # never more in one slip: the most that fit in one booking code (Eddie, 2 Jan 2027)


def _full(find, goal):
    """A slip whose odds really reach the goal. The search rounds the odds of each pick, and over dozens of picks that adds up, so a slip that lands short is looked for again a little higher."""
    aim, got = goal, None
    for _ in range(5):
        got = find(aim)
        odds = math.prod(c["odds"] for c in got) if got else None
        if not got or odds >= goal * target.TOL:
            return got
        aim *= goal / odds * 1.001
    return got


def _reach(pool, goal, picks):
    """([{n, prob, odds}] for every number of picks that reaches the total odds, the picks of the way asked for or else of the likeliest one). At most CODE_PICKS."""
    found = {n: got for n, got in target.best_by_legs(pool, goal, MOST_PICKS)}
    got = _full(lambda g: target.best_for_odds(pool, g), goal)   # the likeliest way, however many picks it takes
    if got and len(got) <= CODE_PICKS:
        found.setdefault(len(got), got)
    elif got and not found:                                      # it needs more than fit: the likeliest way that does fit
        got = _full(lambda g: max((x for _, x in target.best_by_legs(pool, g, CODE_PICKS)), key=lambda x: math.prod(c["prob"] for c in x), default=None), goal)
        if got:
            found = {len(got): got}
    ways = [{"n": n, **target.totals(got)} for n, got in sorted(found.items())]
    if not ways:
        return [], []
    return ways, found[picks if picks in found else max(ways, key=lambda w: w["prob"])["n"]]


MIX_SHARE, MIX_LOSS = 0.3, 0.9                                        # about a third of a slip from picks that win over 90%; not when it then wins less than 0.9 times as often


def _mixed(pool, goal, got):
    """The slip with both kinds of pick: some that win over 90% and some that win 80 to 90%. The likeliest slip stays when the blend would cost too much."""
    wins = lambda x: math.prod(c["prob"] for c in x)
    if not got or len({c["prob"] >= choice.HIGH for c in got}) > 1:
        return got
    high = [x for x in ([c for c in g if c["prob"] >= choice.HIGH] for g in pool) if x]
    a = target.best_for_odds(high, goal ** MIX_SHARE) if high else None
    if not a:
        return got
    used = {c["event_id"] for c in a}
    low = [x for x in ([c for c in g if c["prob"] < choice.HIGH and c["event_id"] not in used] for g in pool) if x]
    b = target.best_for_odds(low, goal * 1.005 / math.prod(c["odds"] for c in a)) if low else None
    return [*a, *b] if b and len(a) + len(b) <= CODE_PICKS and wins(a) * wins(b) >= MIX_LOSS * wins(got) else got


READY = ((2.0, "Small"), (5.0, "Middle"), (10.0, "Big"))          # slips that wait on the Parlay Builder before anything is typed
LONG_SHOT = 0.10                                                    # a slip that wins less often than this gets a warning


def _pool(con, sports, start, end, f, skip):
    """([bets of one game that may go in a slip], {game: basketball?}, games looked at, games the AI left out before)."""
    pool, bb_of, n, left = [], {}, 0, 0
    f = {**f, "scored": today.STRONG and not f["own"]}           # a slip is followed by its results, so only bets a result can settle
    for s in sports:
        rows = find(con, s, start, end, f)
        n += len(rows)
        no = supervise.passed(con, [g["event_id"] for g, _ in rows], "cost", slot_of(choice.parse({}, None, s)))
        for g, cands in rows:
            if g["event_id"] in no:
                left += 1
                continue
            good = [c for c in cands if not c["push"] and choice.fits(c, f) and (f["own"] or c["cost"] <= bet_types.CEILING)]
            if good and g["event_id"] not in skip:
                bb_of[g["event_id"]] = s == "bb"
                pool.append(good)
    return pool, bb_of, n, left


def _span_in(con, sport, now):
    """The days of the games that are already fetched: a slip uses all of them unless he types other days."""
    ids = {"fb": ("sr:sport:1",), "bb": ("sr:sport:2",)}.get(sport, ("sr:sport:1", "sr:sport:2"))
    r = con.execute(f"SELECT MIN(start_ms) AS a, MAX(start_ms) AS z FROM events WHERE full_at IS NOT NULL AND start_ms>? AND COALESCE(sport_id, 'sr:sport:1') IN ({','.join('?' * len(ids))})", (now, *ids)).fetchone()
    day = lambda ms: datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).date()
    return (day(r["a"]), day(r["z"])) if r["a"] else None


def _search(con, goal, picks, pool, bb_of, ask, wide=None, mix=False):
    """(ways, picks, verdicts, games the AI left out, note, games left): the likeliest way to these odds. A game the AI refuses gives way to another one. ask: the AI
    looks at picks it has not decided yet; else only what it decided before counts."""
    dropped, gone = [], set()
    for turn in range(8):
        ways, got = _reach(pool, goal, picks)
        if not got and wide:                                     # wide: the same games with bets that win less often, for odds that are out of reach otherwise
            pool, wide = [p for p in wide if p[0]["event_id"] not in gone], None
            ways, got = _reach(pool, goal, picks)
        elif mix and not picks:
            got = _mixed(pool, goal, got)
            ways = [w for w in ways if w["n"] != len(got)] + [{"n": len(got), **target.totals(got)}] if got else ways
            ways.sort(key=lambda w: w["n"])
        facts = [_facts(con, c, [c], bb_of[c["event_id"]]) for c in got]
        verdicts, note = supervise.complete(con, facts, "cost", task="slip", wait=True) if ask else (supervise.saved(con, facts, "cost", "slip"), None)
        out = {e for e, v in verdicts.items() if v["choice"] is None}
        if not out:
            return ways, got, verdicts, dropped, note, pool
        dropped += [c["match"] for c in got if c["event_id"] in out]
        gone |= out
        pool = [p for p in pool if p[0]["event_id"] not in out]
    return [], [], {}, dropped, None, pool


def _checked(con, name, wanted, pool, bb_of, again=False, wide=None, mix=False):
    """[(ways, picks, verdicts, dropped, note, pool, ai)] for each (odds, number of picks). Picks stand there only when the AI has approved all of them; until
    then they are empty and ai says what it is doing."""
    from . import activity as work
    look = lambda c, ask: [_search(c, goal, n, pool, bb_of, ask, wide, mix) for goal, n in wanted]
    done = lambda g: all(c["event_id"] in g[2] for c in g[1])
    got = look(con, False)
    if not llm.active(con) or all(map(done, got)):
        return [(*g, None) for g in got]

    def check(own, tell):
        return next((g[4] or "It gave no usable answer for one of the picks." for g in look(own, True) if not done(g)), None)
    ai = {**work.work_on(name, check, again), "name": name}
    if not ai["on"]:
        got = look(con, False)
    return [(*g, None) if done(g) else ([], [], {}, g[3], None, g[5], ai) for g in got]


def parlay():
    """The person writes total odds, or opens one of three ready slips; the system finds games and bets of any type that reach them with the best chance. A
    game the AI left out on Value Singles is not used. It may leave another one out here, and then the next best way is found without that game."""
    con, a, now = get_db(), request.args, now_ms()
    sport = a.get("sport") if a.get("sport") in ("fb", "bb") else "both"
    sports = ("fb", "bb") if sport == "both" else (sport,)
    goal, picks = num(a, "odds", None), int(num(a, "picks", 0) or 0)
    usual = _span_in(con, sport, now) or dates.span(usual_days(con, "fb" if sport == "both" else sport))
    first, last = dates.day(a.get("from")) or usual[0], dates.day(a.get("to")) or usual[1]
    wrong = "The first date is after the last one." if last < first else "Total odds must be over 1." if a.get("odds") and (not goal or goal <= 1) else None
    asked = bool(goal) and not wrong
    f = filters_for(con, sports[0], MultiDict({"minp": a.get("minp")}) if a.get("minp") else None)
    skip = [x for x in a.getlist("skip") if x.startswith("sr:match:")][:40]
    legs, ways, total, dropped, ai_note, five, ready, ai = [], [], None, [], None, None, [], None
    pool, bb_of, n_games, left = [], {}, 0, 0
    if not wrong:
        start, end = dates.window(first, last)
        pool, bb_of, n_games, left = _pool(con, sports, max(start, now), end, f, set(skip))
        wide = None
        if not f["own"]:                                         # only when picks that win 8 times in 10 cannot reach the odds
            wide, more, *_ = _pool(con, sports, max(start, now), end, {**f, "minp": choice.WIDER}, set(skip))
            bb_of = {**more, **bb_of}
    if asked:
        goal = min(goal, 10000.0)
        name = "parlay:" + request.full_path
        ways, got, verdicts, dropped, ai_note, pool, ai = _checked(con, name, [(goal, picks)], pool, bb_of, wide=wide, mix=not f["own"])[0]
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
        total = target.totals(got) if got else None
        for s in ("fb", "bb"):
            record.remember(con, [c for c in got if bb_of[c["event_id"]] == (s == "bb")], s, now, own=f["own"])
        if total and total["prob"] < LONG_SHOT and goal > 5:
            easier = target.best_for_odds(pool, 5.0)
            five = target.totals(easier) if easier else None
    elif not wrong:
        found = _checked(con, f"ready:{sport}:{first}:{last}:{n_games}", [(odds, 0) for odds, _ in READY], pool, bb_of, wide=wide, mix=not f["own"])
        for (odds, name), (_, got, *_, ai) in zip(READY, found):
            if got:
                ready.append({"name": name, "goal": odds, **target.totals(got), "picks": [
                    {"match": c["match"], "say": words.say(c["label"], c["home"], c["away"], c, bb_of[c["event_id"]]), "odds": c["odds"]} for c in sorted(got, key=lambda c: c["start_ms"] or 0)]})
    top = math.prod(sorted((max(c["odds"] for c in p) for p in (wide or pool)), reverse=True)[:CODE_PICKS]) if asked and not legs and not ai and (wide or pool) else None
    n_saved = con.execute("SELECT COUNT(*) AS n FROM events WHERE full_at IS NOT NULL AND start_ms>?", (now,)).fetchone()["n"]
    keep = {k: v for k, v in {"odds": f"{goal:g}" if goal else None, "sport": sport, "minp": a.get("minp") if f["own"] else None, "from": dates.show(first.isoformat()), "to": dates.show(last.isoformat())}.items() if v}
    return render_template("simple/parlay.html", best=_best(con), legs=legs, ways=ways, total=total, goal=goal, sport=sport, f=f, wins=list(choice.WINS), asked=asked, wrong=wrong, dropped=dropped, ready=ready, keep=keep,
                           skip=skip, five=five, top=top, most=CODE_PICKS, ai=ai, left=left, n_games=n_games, n_saved=n_saved, ai_note=ai_note, from_day=dates.show(first.isoformat()), to_day=dates.show(last.isoformat()))


@bp.post("/build/again")
def ai_again():
    """The AI could not finish a slip: try once more."""
    from . import activity as work
    back = request.args.get("back") or ""
    for k in [k for k, v in work._WORK.items() if not v["on"] and k.startswith(("parlay:", "ready:"))]:
        work._WORK.pop(k, None)
    return redirect(back if back.startswith("/build") else url_for("simple.build"))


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
    soon = record.closing_soon(con, now)
    view = "picks" if request.args.get("view") == "picks" else "codes"
    return render_template(
        "simple/results.html", view=view, mine=code_results.mine(con, now) if view == "codes" else [], hub=record.fetched_codes(con), closing=snippets.events_snippet(soon) if soon else None, n_closing=len(soon), days=record.picks(con, now), groups=groups, money=money["total"], month=money["this_month"], bets=money["rows"],
        shown_clv=shown_clv, bands=record.calibration(con), scorecard=record.groq_scorecard(con), by_type=record.by_type(con), gaps=outside.summary(con), outside_on=outside.active(con),
        codes=[c["code"] for c in store.codes(con)], limit=store.settings(con).get("monthly_limit"), msgs=msgs,
        scores=snippets.events_snippet(sorted(waiting.items())[:40]) if waiting else None, n_waiting=len(waiting))


@bp.post("/my-codes")
def my_code():
    """Copy marks a code as used. He can take that back, or take the code off the list."""
    con, code, do = get_db(), (request.form.get("code") or "").upper(), request.form.get("do")
    if CODE_RE.match(code):
        if do == "used":
            store.add_my_code(con, code, used=True)
        elif do == "unused":
            con.execute("UPDATE my_codes SET used=0 WHERE code=?", (code,))
        elif do == "remove":
            con.execute("DELETE FROM my_codes WHERE code=?", (code,))
        con.commit()
    return ("", 204) if request.form.get("quiet") else redirect(url_for("simple.my_results"))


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
    return redirect(url_for("simple.my_results", view="picks") + "#picks")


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
