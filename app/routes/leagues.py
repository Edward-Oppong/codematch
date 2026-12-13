"""Section 2: leagues. Every game in the leagues and dates the user picks, with one pick per game."""
from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from . import day_range, now_ms, num
from .. import store
from ..analysis import calibrate, features, markets, picks, poisson, reasoning
from ..analysis import flow
from ..analysis import target as reach
from ..db import get_db
from ..sources.sportybet import parse, snippets

bp = Blueprint("leagues", __name__, url_prefix="/leagues")


def _settled_calibration(con):
    """Return {canonical_family: edge_fraction} from settled code legs, if enough history exists."""
    from ..analysis import settle
    codes = [c["code"] for c in store.codes(con)]
    if not codes:
        return {}
    res, manual = store.results(con), store.manual_results(con)
    if not res and not manual:
        return {}
    all_legs = store.load_all_legs(con)
    settled_legs = []
    for c in codes:
        legs = all_legs.get(c, [])
        if legs:
            s = settle.settle_code(legs, res, manual, c)
            settled_legs.extend(l for l in s["legs"] if l.get("status") in ("won", "lost"))
    return calibrate.calibration_adjustments(settled_legs) if settled_legs else {}


def _match_consensus(consensus, r):
    """Look up how many saved/hub codes include this pick."""
    eid = r["event_id"]
    lbl = r.get("label") or ""
    if ": " in lbl:
        mkt, pck = lbl.split(": ", 1)
        n = consensus.get((eid, mkt.lower(), pck.lower()))
        if n:
            return n
    odesc = (r.get("odesc") or "").lower()
    if odesc:
        for (ceid, _mkt, cpck), n in consensus.items():
            if ceid == eid and cpck == odesc:
                return n
    return 0


@bp.get("/")
def index():
    if request.args.get("mode") == "screen":
        return screen()
    con = get_db()
    imported = store.imported_leagues(con, sport_id="sr:sport:1")
    start, end, start_ms, end_ms = day_range(request.args)
    chosen = request.args.getlist("tid") or [l["tournament_id"] for l in imported]
    fams = [f for f in request.args.getlist("fam") if f in markets.FAMILIES] or ["goals"]
    z = request.args.get("zone", "low")
    lo, hi = picks.zone_range(z) or (num(request.args, "mino", 1.0), num(request.args, "maxo", 1000.0))
    dir_filter = request.args.get("dir", "all").strip()
    if dir_filter not in ("all", "no_unders", "no_extreme_under", "over"):
        dir_filter = "all"
    f = {"minp": num(request.args, "minp", 0), "maxp": num(request.args, "maxp", 100),
         "by": "return" if request.args.get("by") == "return" else "prob",
         "upcoming": request.args.get("upcoming", "1" if not request.args else "") == "1",
         "dir": dir_filter}
    blocked = store.banned_ids(con)
    now = now_ms()
    goal = num(request.args, "todds", None)
    goal = min(max(goal, 1.01), 10000.0) if goal else None
    rows, scanned, no_pick, games = [], 0, 0, []
    listed = [g for g in store.list_events(con, start_ms, end_ms, chosen, sport_id="sr:sport:1")
              if not (f["upcoming"] and (g["start_ms"] or 0) < now)]
    blocked |= store.ensure_picks(con, [g["event_id"] for g in listed])
    listed = reasoning.dedupe_by_game([g for g in listed if g["event_id"] not in blocked])
    cal_adj = _settled_calibration(con)
    listed_ids = [g["event_id"] for g in listed]
    priced_by_game = store.load_picks(con, listed_ids, fams, f["minp"] / 100, f["maxp"] / 100, lo, hi)
    all_by_game = priced_by_game if set(fams) >= set(markets.MAIN_FAMILIES) else store.load_picks(con, listed_ids, markets.MAIN_FAMILIES)
    steam = store.steam_map(con, listed_ids)
    consensus = store.consensus_counts(con, listed_ids)
    for g in listed:
        scanned += 1
        eid = g["event_id"]
        priced = priced_by_game[eid]
        if dir_filter == "no_unders":
            priced = {k: v for k, v in priced.items() if "Under" not in k}
        elif dir_filter == "no_extreme_under":
            priced = {k: v for k, v in priced.items() if not any(x in k for x in ("Under 4", "Under 5", "Under 6"))}
        elif dir_filter == "over":
            priced = {k: v for k, v in priced.items() if "Over" in k or "Under" not in k}
        sr_ctx = features.sportradar_match_context(con, g["home"], g["away"], sport_id="sr:sport:1", event_id=eid)
        ev_steam = {lbl: pct for (seid, lbl), pct in steam.items() if seid == eid}
        ev_cons = {pck: n for (ceid, _mkt, pck), n in consensus.items() if ceid == eid}
        ev_age = (((now / 1000.0) - g["saved_at"]) / 3600.0) if g.get("saved_at") else None
        mr = reasoning.reason_match(
            all_by_game.get(eid) or priced,
            sr_ctx=sr_ctx, start_ms=g.get("start_ms"), sport_id="sr:sport:1",
            steam_map=ev_steam, cal_adj=cal_adj, consensus_map=ev_cons,
            odds_age_hours=ev_age, event_id=eid, tournament=g.get("tournament"),
        )
        # Filter AVOID picks (blowout/pricing traps) BEFORE selecting best pick or building Target Odds
        safe_priced = {
            k: v for k, v in priced.items()
            if not v.get("cond") and (mr["by_label"].get(k) or {}).get("verdict") != "AVOID"
        }
        if not safe_priced:
            no_pick += 1
            continue
        if goal:
            cands = reach.from_priced(eid, f'{g["home"]} v {g["away"]}', safe_priced,
                                      f["minp"] / 100, f["maxp"] / 100, lo, hi)
            for c in cands:
                r_obj = mr["by_label"].get(c["label"])
                c.update(start_ms=g["start_ms"], tournament=g["tournament"],
                         rank_prob=r_obj["reasoned_prob"] if r_obj else c.get("prob"), reason=r_obj)
            games.append(cands)
        if f["by"] == "prob":
            best_lbl = max(
                safe_priced,
                key=lambda k: (
                    (mr["by_label"].get(k) or {}).get("reasoned_prob", safe_priced[k].get("prob") or 0),
                    (mr["by_label"].get(k) or {}).get("reasoned_score", safe_priced[k].get("ret") or 0),
                ),
            )
        else:
            best_lbl = max(
                safe_priced,
                key=lambda k: (
                    (mr["by_label"].get(k) or {}).get("reasoned_score", safe_priced[k].get("ret") or 0),
                    safe_priced[k].get("ret") or 0,
                ),
            )
        bp_ = picks.best_pick(None, fams, f["minp"] / 100, f["maxp"] / 100, lo, hi, f["by"],
                              priced={best_lbl: safe_priced[best_lbl]}, cal_adj=cal_adj)
        if not bp_:
            no_pick += 1
            continue
        bp_["reason"] = mr["by_label"].get(bp_["pick"])
        rows.append({**{k: g[k] for k in ("event_id", "home", "away", "tournament", "start_ms", "saved_at",
                                         "n_markets")}, **bp_, "sr": sr_ctx})
    # with a target, the code is built most likely first (that fits the most picks); otherwise rank as asked
    target = num(request.args, "target", None)
    by_prob = f["by"] == "prob" or bool(target)
    rows.sort(key=lambda r: -(r["prob"] if by_prob else r["ret"]))
    picks.with_running_accumulator(rows)
    # target chance: keep adding picks while the code still wins at least this often
    code = None
    if target and rows:
        for r in rows:
            r["beyond"] = r["acc_prob"] * 100 < target - 1e-9
        n = sum(1 for r in rows if not r["beyond"])
        code = {"n": n, "target": target, "row": rows[n - 1] if n else None, "next": rows[n] if n < len(rows) else None}
    # target odds: the code that reaches them with the highest chance, next to stacking the most likely picks
    best = None
    if goal:
        legs = reach.best_for_odds(games, goal)
        legs = sorted(legs or [], key=lambda l: -l["prob"])
        best = {"goal": goal, "legs": legs, "t": reach.totals(legs),
                "stacked": reach.totals(reach.stack_safest(games, goal))}
    d, dir_saved = store.directory(con)
    top, cats = parse.parse_directory(d) if d else ([], [])
    new_ids = store.new_leagues(con) if d else set()
    new = [(c["name"], t) for c in cats for t in c.get("tournaments", []) if t["id"] in new_ids]
    return render_template("leagues/index.html", imported=imported, chosen=set(chosen), fams=fams,
                           all_fams=markets.MAIN_FAMILIES, zones=picks.ZONES, zone=z, f=f, rows=rows,
                           scanned=scanned, no_pick=no_pick, start=start, end=end, top=top, cats=cats,
                           target="" if target is None else f"{target:g}", code=code, best=best,
                           todds="" if goal is None else f"{goal:g}",
                           show_all_url=url_for("leagues.index", **{k: request.args.getlist(k) for k in request.args
                                                                    if k != "tid"}),
                           all_chosen=set(chosen) == {l["tournament_id"] for l in imported},
                           league_only=sum(1 for r in rows if r["n_markets"] < 100),
                           directory_snippet=snippets.directory_snippet(), has_directory=bool(d),
                           dir_saved=dir_saved, new_leagues=new, n_leagues=sum(len(c.get("tournaments", [])) for c in cats))


DEFAULT_BET = "team_goals|Over 0.5"
RANKS = {"prob": "highest chance", "margin": "smallest market margin", "odds": "highest odds"}


def screen():
    """Choose the bet, find the teams: every pick of the chosen bet types in the chosen games, with home and away
    versions of a team bet merged into one list of teams, and the highest-chance code for a target total odds."""
    from ..analysis import bettypes
    con = get_db()
    a = request.args
    imported = store.imported_leagues(con, sport_id="sr:sport:1")
    start, end, start_ms, end_ms = day_range(a)
    chosen = a.getlist("tid") or [l["tournament_id"] for l in imported]
    sent = a.get("sent") == "1"                      # the form was submitted (unticked boxes then mean off)
    upcoming = a.get("upcoming") == "1" if sent else True
    one = a.get("one") == "1" if sent else True
    noconf = a.get("noconf") == "1" if sent else True
    side = a.get("side") if a.get("side") in ("home", "away") else ""
    mino, maxo = num(a, "mino", 1.0), num(a, "maxo", 1000.0)
    minp = min(max(num(a, "minp", 0.0), 0.0), 100.0)
    rank = a.get("rank") if a.get("rank") in RANKS else "prob"
    goal = num(a, "todds", None)
    goal = min(max(goal, 1.01), 10000.0) if goal else None
    try:
        max_legs = max(1, min(int(a.get("maxlegs") or 6), 50))
    except ValueError:
        max_legs = 6
    now = now_ms()
    games = [g for g in store.list_events(con, start_ms, end_ms, chosen, sport_id="sr:sport:1") if not (upcoming and (g["start_ms"] or 0) < now)]
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games])
    ids = [g["event_id"] for g in games if g["event_id"] not in blocked]

    # the bet types on offer in these games, by category
    types = store.bet_types(con, ids)
    have = {t["bkey"] for t in types}
    keys = [k for k in a.getlist("bt") if k in have] or ([DEFAULT_BET] if DEFAULT_BET in have and not sent else [])
    groups = []
    for cat, label in bettypes.CATS:
        ts = sorted((t for t in types if t["cat"] == cat), key=lambda t: bettypes.sort_key(t["bkey"]))
        if ts:
            groups.append({"cat": cat, "label": label, "types": ts, "n_on": sum(1 for t in ts if t["bkey"] in keys)})

    rows = store.screen_picks(con, ids, keys, mino, maxo)
    for r in rows:
        r["reliable"] = bool(r["prob_ok"])
        r["team"] = r["home"] if r["side"] == "home" else r["away"] if r["side"] == "away" else None
        r["opponent"] = r["away"] if r["side"] == "home" else r["home"] if r["side"] == "away" else None
        r["zone"] = picks.zone(r["odds"])
        r["sel"] = {"eventId": r["event_id"], "marketId": r["mid"], "specifier": r["spec"], "outcomeId": r["oid"]}
    if side:
        rows = [r for r in rows if r["side"] in (None, side)]
    if minp > 0:
        rows = [r for r in rows if r["reliable"] and r["prob"] * 100 >= minp - 1e-9]
    order = {"prob": lambda r: (not r["reliable"], -(r["prob"] if r["reliable"] else 0), -r["odds"]),
             "margin": lambda r: (r["mkt_kept"] is None, r["mkt_kept"] if r["mkt_kept"] is not None else 0, -r["odds"]),
             "odds": lambda r: (-r["odds"], not r["reliable"])}[rank]
    rows.sort(key=order)
    shown, dropped = _one_or_compatible(rows, one, noconf)

    # main feature: the highest-chance codes that reach the target total odds, one per number of selections
    combos, n_usable = [], 0
    if goal:
        per_game = {}
        for r in rows:
            if r["reliable"] and not r["push"]:
                per_game.setdefault(r["event_id"], []).append(r)
        n_usable = len(per_game)
        for k, legs in reach.best_by_legs(list(per_game.values()), goal, max_legs):
            legs = sorted(legs, key=lambda l: -l["prob"])
            combos.append({"k": k, "legs": legs, "t": reach.totals(legs)})
        combos.sort(key=lambda c: -c["t"]["prob"])
    return render_template("leagues/screen.html", imported=imported, chosen=set(chosen),
                           all_chosen=set(chosen) == {l["tournament_id"] for l in imported}, start=start, end=end,
                           upcoming=upcoming, one=one, noconf=noconf, side=side, mino=mino, maxo=maxo, minp=minp,
                           rank=rank, ranks=RANKS, goal=goal, max_legs=max_legs, groups=groups, keys=set(keys),
                           rows=shown, dropped=dropped, n_games=len(ids), combos=combos, n_usable=n_usable,
                           n_unreliable=sum(1 for r in shown if not r["reliable"]), zl=picks.ZONE_LABEL,
                           cat_label=bettypes.CAT_LABEL,
                           names={t["bkey"]: t["bname"] for t in types})


def _one_or_compatible(rows, one, noconf):
    """rows in rank order. one: keep only the first pick of each match. noconf: drop a pick that can't win together
    with a pick of the same match kept above it. Returns (kept rows, number dropped)."""
    if not one and not noconf:
        return rows, 0
    kept, by_game = [], {}
    for r in rows:
        mine = by_game.setdefault(r["event_id"], [])
        if one and mine:
            continue
        if noconf and mine:
            m = markets._masks(r["mid"], r["spec"], r["odesc"] or "", r["home"], r["away"])
            if m and any(o[0] == m[0] and not (o[2] & m[2]) for o in (x["_m"] for x in mine) if o):
                continue
            r["_m"] = m
        elif noconf:
            r["_m"] = markets._masks(r["mid"], r["spec"], r["odesc"] or "", r["home"], r["away"])
        mine.append(r)
        kept.append(r)
    return kept, len(rows) - len(kept)


def _sr_singles_signal(sr_ctx: dict, label: str) -> float:
    """Bounded [-0.03, +0.03] sharp_score adjustment from Sportradar form_5 and venue standings."""
    if not sr_ctx:
        return 0.0
    h = sr_ctx.get("home") or {}
    a = sr_ctx.get("away") or {}
    h_st = h.get("standing") or {}
    a_st = a.get("standing") or {}
    low = (label or "").lower()
    adj = 0.0

    is_home_pick = low.startswith("1x2: home") or low.startswith("dc: home") or low.startswith("home ")
    is_away_pick = low.startswith("1x2: away") or low.startswith("dc: draw or away") or low.startswith("away ")

    if is_home_pick:
        if h.get("form_5") is not None:
            f5 = max(0.75, min(1.30, float(h["form_5"])))
            adj += (f5 - 1.0) * 0.06
        if h_st.get("pos_home") and a_st.get("pos_away"):
            if h_st["pos_home"] <= a_st["pos_away"] - 4:
                adj += 0.01
            elif h_st["pos_home"] >= a_st["pos_away"] + 6:
                adj -= 0.01
    elif is_away_pick:
        if a.get("form_5") is not None:
            f5 = max(0.75, min(1.30, float(a["form_5"])))
            adj += (f5 - 1.0) * 0.06
        if a_st.get("pos_away") and h_st.get("pos_home"):
            if a_st["pos_away"] <= h_st["pos_home"] - 4:
                adj += 0.01
            elif a_st["pos_away"] >= h_st["pos_home"] + 6:
                adj -= 0.01
    elif "over" in low or "btts: yes" in low:
        ph, pa = h_st.get("played_home"), a_st.get("played_away")
        if ph and pa and ph >= 3 and pa >= 3:
            h_rate = ((h_st.get("gf_home") or 0) + (h_st.get("ga_home") or 0)) / ph
            a_rate = ((a_st.get("gf_away") or 0) + (a_st.get("ga_away") or 0)) / pa
            avg_goals = 0.5 * (h_rate + a_rate)
            if avg_goals >= 3.0:
                adj += 0.01
            elif avg_goals <= 2.0:
                adj -= 0.01

    return round(max(-0.03, min(0.03, adj)), 4)


@bp.get("/singles")
def singles():
    """Value Singles Scanner: Finds single-match picks where SportyBet takes the smallest cut (highest expected return),
    with Kelly stake sizing and safe alternatives, turning the focus from negative-EV accumulators to sharp singles."""
    con = get_db()
    imported = store.imported_leagues(con, sport_id="sr:sport:1")
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)
    chosen = request.args.getlist("tid") or [l["tournament_id"] for l in imported]
    upcoming = request.args.get("upcoming", "1" if "start" not in request.args else "") == "1"
    now = now_ms()
    games = [g for g in store.list_events(con, start_ms, end_ms, chosen, sport_id="sr:sport:1")
             if not (upcoming and (g["start_ms"] or 0) < now)]
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games])
    ids = [g["event_id"] for g in games if g["event_id"] not in blocked]

    mino = num(request.args, "mino", 1.15)
    maxo = num(request.args, "maxo", 10.0)
    minp = num(request.args, "minp", 30.0) / 100.0
    min_ret = num(request.args, "minret", 90.0) / 100.0
    fam = request.args.get("fam", "").strip()
    zone = request.args.get("zone", "").strip()
    if zone not in ("low", "medium", "high"):
        zone = ""
    by = request.args.get("by", "reasoned").strip()
    if by not in ("reasoned", "sharp", "prob", "return", "odds", "kickoff"):
        by = "reasoned"
    dir_filter = request.args.get("dir", "no_unders").strip()
    one = request.args.get("one", "1") == "1"

    if zone == "low":
        mino, maxo = max(mino, 1.10), min(maxo, 1.50)
    elif zone == "medium":
        mino, maxo = max(mino, 1.50), min(maxo, 2.00)
    elif zone == "high":
        mino, maxo = max(mino, 2.00), maxo

    cfg = store.settings(con)
    bankroll = cfg.get("bankroll")
    # Load all eligible candidates across games first so all analyses collaborate BEFORE choosing 1 pick per game
    cand_limit = 5000 if (one or by in ("reasoned", "sharp")) else 200
    rows = store.value_singles(con, ids, mino=mino, maxo=maxo, minp=minp, min_ret=min_ret,
                               family=fam or None, order_by="ret" if by in ("sharp", "reasoned") else by,
                               direction=dir_filter, one_per_game=False, limit=cand_limit)

    row_eids = list({r["event_id"] for r in rows})
    steam = store.steam_map(con, row_eids)
    consensus = store.consensus_counts(con, row_eids)
    cal_adj = _settled_calibration(con)
    all_picks_by_game = store.load_picks(con, row_eids, markets.MAIN_FAMILIES) if row_eids else {}
    sr_cache = {}
    mr_cache = {}

    # Fit implied Poisson goal model once per unique game in results
    poisson_fits = {}
    if row_eids:
        store._id_table(con, row_eids)
        anchor_rows = con.execute("""
            SELECT p.event_id, p.label, p.prob, p.odds FROM picks p
            JOIN sel_ids s ON s.event_id = p.event_id
            WHERE p.prob_ok = 1 AND p.cond = 0
              AND (p.label LIKE '1X2:%' OR p.label LIKE '%2.5%' OR p.label LIKE '%3.5%' OR p.label LIKE '%4.5%')
        """).fetchall()
        by_eid = {}
        for ar in anchor_rows:
            by_eid.setdefault(ar["event_id"], []).append(dict(ar))
        for eid, plist in by_eid.items():
            poisson_fits[eid] = poisson.fit_event(plist)

    for r in rows:
        r["sel"] = {"eventId": r["event_id"], "marketId": r["mid"], "specifier": r["spec"] or "", "outcomeId": r["oid"]}
        r["zone"] = picks.zone(r["odds"])
        r["margin"] = (1.0 - r["ret"]) * 100 if r.get("ret") is not None else None
        b = r["odds"]
        p = r["prob"]
        edge = (p * b) - 1.0
        r["edge"] = edge * 100.0
        r["kelly_q"] = max(0.0, (edge / (b - 1.0)) * 25.0) if edge > 0 and b > 1.0 else 0.0
        r["kelly_cash"] = (bankroll * (r["kelly_q"] / 100.0)) if bankroll and r["kelly_q"] > 0 else ((bankroll * 0.01) if bankroll else None)

        # Combined signals: Steam + Poisson + Calibration + Consensus + SportyBet Reasoning
        r["steam_pct"] = steam.get((r["event_id"], r["label"]))
        r["sharp_steam"] = r["steam_pct"] is not None and r["steam_pct"] <= -2.0 and (r.get("ret") or 0) >= 0.90
        fit = poisson_fits.get(r["event_id"])
        r["poisson_xg"] = fit["total_xg"] if fit else None
        r["poisson_edge"] = poisson.edge_vs_model(fit, r["label"], p)
        mkt_part = r["label"].split(":", 1)[0] if ":" in r["label"] else r["label"]
        r["cal_edge"] = cal_adj.get(calibrate._market_family(mkt_part))
        r["consensus_n"] = _match_consensus(consensus, r)
        eid = r["event_id"]
        if eid not in sr_cache:
            sr_cache[eid] = features.sportradar_match_context(con, r["home"], r["away"], sport_id="sr:sport:1", event_id=eid)
        sr_ctx = sr_cache[eid]
        r["sr"] = sr_ctx
        r["sr_signal"] = _sr_singles_signal(sr_ctx, r["label"])

        if eid not in mr_cache:
            ev_steam = {lbl: pct for (seid, lbl), pct in steam.items() if seid == eid}
            ev_cons = {pck: n for (ceid, _mkt, pck), n in consensus.items() if ceid == eid}
            ev_age = (((now / 1000.0) - r["saved_at"]) / 3600.0) if r.get("saved_at") else None
            mr_cache[eid] = reasoning.reason_match(
                all_picks_by_game.get(eid) or {},
                sr_ctx=sr_ctx,
                start_ms=r.get("start_ms"),
                sport_id="sr:sport:1",
                steam_map=ev_steam,
                cal_adj=cal_adj,
                consensus_map=ev_cons,
                odds_age_hours=ev_age,
                event_id=eid,
                tournament=r.get("tournament"),
            )
        mr = mr_cache[eid]
        r_obj = mr["by_label"].get(r["label"])
        if r_obj is None:
            r_obj = reasoning.reason_pick(
                r["label"], r, mr["ctx"],
                steam_pct=r["steam_pct"], cal_edge=r["cal_edge"],
                consensus_n=r["consensus_n"],
                odds_age_hours=(((now / 1000.0) - r["saved_at"]) / 3600.0) if r.get("saved_at") else None,
            )
        if r_obj is not None and r["poisson_edge"] is None:
            low_l = (r["label"] or "").lower()
            c_fit = (mr["ctx"].get("corners_fit") or {}).get("reasoned") if "corner" in low_l else ((mr["ctx"].get("bookings_fit") or {}).get("reasoned") if "booking" in low_l else None)
            if c_fit is not None:
                c_mp = poisson.count_market_prob(c_fit, r["label"])
                if c_mp is not None:
                    r["poisson_edge"] = round(c_mp - p, 4)
        r["reason"] = r_obj

        score = (r.get("ret") or 0.9) * 0.85 + (r_obj["reasoned_ev"] * 1.2 if r_obj else 0.0)
        if r["sharp_steam"]:
            score += 0.04
        if r["poisson_edge"] is not None:
            score += max(-0.06, min(0.06, r["poisson_edge"] * 0.5))
        if r["cal_edge"] is not None:
            score += r["cal_edge"] * 0.5
        if r["consensus_n"] >= 2:
            score += 0.02
        score += r["sr_signal"]
        r["sharp_score"] = round(score, 4)

    if by in ("reasoned", "sharp"):
        rows = [r for r in rows if not (r.get("reason") and r["reason"]["verdict"] == "AVOID")]

    if by == "reasoned":
        rows.sort(key=lambda r: -(r["reason"]["reasoned_score"] if r.get("reason") else r["sharp_score"]))
    elif by == "sharp":
        rows.sort(key=lambda r: -r["sharp_score"])

    if one:
        rows = reasoning.dedupe_by_game(rows, limit=100)
        if by == "reasoned" and not zone:
            rows = reasoning.interleave_by_zone(rows, limit=100)
    else:
        rows = rows[:100]

    return render_template("leagues/singles.html", rows=rows, n_games=len(ids),
                           start=start, end=end, upcoming=upcoming, imported=imported, chosen=set(chosen),
                           all_chosen=set(chosen) == {l["tournament_id"] for l in imported},
                           mino=mino, maxo=maxo, minp=minp * 100.0, min_ret=min_ret * 100.0,
                           zones=picks.ZONES, zone=zone, bankroll=bankroll, fam=fam, by=by, dir=dir_filter, one=one,
                           cal_warnings=[fam for fam, edge in cal_adj.items() if isinstance(edge, (int, float)) and edge < -0.01],
                           show_all_url=url_for("leagues.singles", **{k: request.args.getlist(k) for k in request.args if k != "tid"}))


@bp.get("/parlay")
def parlay():
    """Custom Parlay Generation Suite:
    1. Target Odds Optimizer (Dynamic Knapsack)
    2. Time-Staggered Hedging Engine (Progressive Cash-out Timeline)
    3. Zone-Structured Engine (Anchor - Engine - Multiplier)
    4. Round-Robin & System Permutations (Loss-Resistant Bets)
    """
    con = get_db()
    imported = store.imported_leagues(con, sport_id="sr:sport:1")
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)
    chosen = request.args.getlist("tid") or [l["tournament_id"] for l in imported]
    upcoming = request.args.get("upcoming", "1" if "start" not in request.args else "") == "1"
    now = now_ms()
    games_raw = [g for g in store.list_events(con, start_ms, end_ms, chosen, sport_id="sr:sport:1")
                 if not (upcoming and (g["start_ms"] or 0) < now)]
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games_raw])
    games_raw = reasoning.dedupe_by_game([g for g in games_raw if g["event_id"] not in blocked])
    ids = [g["event_id"] for g in games_raw]

    strat = request.args.get("strat", "target")
    if strat not in ("target", "round_robin"):
        strat = "target"  # staggered/zone removed from UI; redirect legacy links to target

    from ..analysis import flow, parlay_builder
    priced_by_game = store.load_picks(con, ids, markets.MAIN_FAMILIES, minp=0.15, maxp=1.0, mino=1.10, maxo=10.0)
    steam = store.steam_map(con, ids)
    consensus = store.consensus_counts(con, ids)
    cal_adj = _settled_calibration(con)
    dir_filter = request.args.get("dir", "no_unders").strip()
    reason_guard = request.args.get("reason_guard", "1") == "1"
    game_pool = []
    for g in games_raw:
        eid = g["event_id"]
        priced = priced_by_game.get(eid, {})
        if priced:
            fit = poisson.fit_event([{"label": k, "prob": v.get("prob"), "odds": v.get("odds")} for k, v in priced.items()])
            sr_ctx = features.sportradar_match_context(con, g["home"], g["away"], sport_id="sr:sport:1", event_id=eid)
            ev_steam = {lbl: pct for (seid, lbl), pct in steam.items() if seid == eid}
            ev_cons = {pck: n for (ceid, _mkt, pck), n in consensus.items() if ceid == eid}
            ev_age = (((now / 1000.0) - g["saved_at"]) / 3600.0) if g.get("saved_at") else None
            mr = reasoning.reason_match(
                priced, sr_ctx=sr_ctx, start_ms=g.get("start_ms"), sport_id="sr:sport:1",
                steam_map=ev_steam, cal_adj=cal_adj, consensus_map=ev_cons,
                odds_age_hours=ev_age, event_id=eid, tournament=g.get("tournament"),
            )
            candidates = reach.from_priced(eid, f'{g["home"]} v {g["away"]}', priced,
                                           minp=0.15, maxp=1.0, mino=1.10, maxo=10.0)
            if dir_filter == "no_extreme_under":
                candidates = [c for c in candidates if not any(x in c["label"] for x in ("Under 4", "Under 5", "Under 6"))]
            elif dir_filter == "no_unders":
                candidates = [c for c in candidates if "Under" not in c["label"]]
            elif dir_filter == "over":
                candidates = [c for c in candidates if "Over" in c["label"] or "Under" not in c["label"]]
            for c in candidates:
                mkt_part = c["label"].split(":", 1)[0] if ":" in c["label"] else c["label"]
                r_obj = mr["by_label"].get(c["label"])
                c.update(
                    start_ms=g.get("start_ms"),
                    tournament=g.get("tournament"),
                    steam_pct=steam.get((eid, c["label"])),
                    poisson_xg=fit["total_xg"] if fit else None,
                    poisson_edge=poisson.edge_vs_model(fit, c["label"], c.get("prob")),
                    cal_edge=cal_adj.get(calibrate._market_family(mkt_part)),
                    reason=r_obj,
                    rank_prob=r_obj["reasoned_prob"] if r_obj else c.get("prob"),
                )
            if reason_guard:
                candidates = [c for c in candidates if not (c.get("reason") and c["reason"]["verdict"] == "AVOID")]
            if candidates:
                game_pool.append([flow.normalize_candidate(c) for c in candidates])

    target_odds = min(max(num(request.args, "target_odds", 3.50), 1.05), 1000.0)
    min_legs = max(1, min(int(num(request.args, "min_legs", 2)), 20))
    max_legs = max(min_legs, min(int(num(request.args, "max_legs", 8)), 30))
    min_chance = min(max(num(request.args, "min_chance", 50.0), 5.0), 95.0) / 100.0

    n_legs = max(2, min(int(num(request.args, "n_legs", 4)), 10))
    min_gap = max(60, min(int(num(request.args, "min_gap", 105)), 720))

    preset_key = request.args.get("preset", "anchor_engine")

    pool_size = max(3, min(int(num(request.args, "pool_size", 5)), 8))
    fold_size = max(2, min(int(num(request.args, "fold_size", 3)), pool_size - 1))
    unit_stake = max(1.0, num(request.args, "unit_stake", 10.0))

    if strat == "target":
        result = parlay_builder.build_target_odds(game_pool, target_odds=target_odds,
                                                  min_legs=min_legs, max_legs=max_legs,
                                                  min_chance=min_chance)
    elif strat == "round_robin":
        result = parlay_builder.build_round_robin(game_pool, pool_size=pool_size, fold_size=fold_size,
                                                  unit_stake=unit_stake, min_chance=min_chance)
    else:
        result = parlay_builder.build_target_odds(game_pool, target_odds=target_odds,
                                                  min_legs=min_legs, max_legs=max_legs,
                                                  min_chance=min_chance)

    return render_template("leagues/parlay.html", strat=strat, result=result,
                           presets=parlay_builder.PRESETS, preset_key=preset_key,
                           target_odds=target_odds, min_legs=min_legs, max_legs=max_legs,
                           min_chance=min_chance * 100.0, n_legs=n_legs, min_gap=min_gap,
                           pool_size=pool_size, fold_size=fold_size, unit_stake=unit_stake,
                           n_games=len(ids), start=start, end=end, upcoming=upcoming,
                           imported=imported, chosen=set(chosen), dir=dir_filter,
                           all_chosen=set(chosen) == {l["tournament_id"] for l in imported},
                           zones=picks.ZONES,
                           show_all_url=url_for("leagues.parlay", **{k: request.args.getlist(k) for k in request.args if k != "tid"}))


def _ticked(con, tids):
    """[(tournament id, 'Country League')] for the ticked leagues, named from the league list."""
    d, _ = store.directory(con)
    names = {}
    if d:
        for c in parse.parse_directory(d)[1]:
            for t in c.get("tournaments", []):
                names[t["id"]] = f'{c["name"]} {t["name"]}'
    return [(t, names.get(t, t)) for t in dict.fromkeys(tids) if t]


@bp.get("/fetch")
def fetch():
    """Console code for the ticked leagues: the fallback when the CodeMatch button can't be used."""
    leagues = _ticked(get_db(), request.args.getlist("tid"))
    return render_template("leagues/fetch.html", leagues=leagues,
                           snippet=snippets.leagues_snippet(leagues) if leagues else None)


@bp.post("/queue")
def queue():
    """Queue the ticked leagues for the CodeMatch button, straight from the league picker."""
    from .bridge import make_job
    con = get_db()
    leagues = _ticked(con, request.form.getlist("tid"))
    if not leagues:
        return jsonify(error="Tick at least one league first."), 400
    snip = snippets.leagues_snippet(leagues)
    label = leagues[0][1] if len(leagues) == 1 else f"{len(leagues)} leagues"
    job = make_job(con, label, snip.requests)
    if job:
        job["league_import"] = True
        from .bridge import _save
        _save(con, job)
    return jsonify(id=job["id"], n=len(job["requests"]))


@bp.post("/directory/queue")
def queue_directory():
    """Fetch the league list again with the CodeMatch button, so leagues and tournaments added on SportyBet since
    the last fetch can be ticked."""
    from .bridge import make_job
    job = make_job(get_db(), "the league list", snippets.directory_snippet().requests)
    return jsonify(id=job["id"], n=len(job["requests"]))


@bp.post("/delete")
def delete():
    store.delete_league(get_db(), request.form.get("tid", ""))
    return redirect(url_for("leagues.index"))


@bp.get("/<path:tid>")
def league(tid):
    con = get_db()
    games = store.list_events(con, tournament_ids=[tid])
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games])
    games = [g for g in games if g["event_id"] not in blocked]
    now = now_ms()
    upcoming = [g for g in games if (g["start_ms"] or 0) >= now]
    ids = [g["event_id"] for g in games]
    priced = store.load_picks(con, ids, ["goals"])
    present = store.families_of(con, ids)
    for g in games:
        g.update(picks.headline(None, priced[g["event_id"]]),
                 fams={f: f in present.get(g["event_id"], ()) for f in markets.FAMILIES})
    name = games[0]["tournament"] if games else tid
    if games and games[0].get("category"):
        name = f'{games[0]["category"]} {name}'
    partial = [(g["event_id"], f'{g["home"]} v {g["away"]}') for g in upcoming if g["n_markets"] < 100]
    return render_template("leagues/league.html", tid=tid, name=name, games=games, n_upcoming=len(upcoming),
                           league_snippet=snippets.leagues_snippet([(tid, name)]),
                           games_snippet=snippets.events_snippet(partial) if partial else None, n_partial=len(partial),
                           saved=max((g["saved_at"] for g in games), default=None))
