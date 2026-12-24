"""Basketball analysis section: leagues, value singles, parlay builder, market screener, games & steam."""
from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from . import day_range, now_ms, num
from .. import store
from ..analysis import basketball, basketball_model, bb_backtest, bb_elo, bb_rating, bettypes, calibrate, devig, features, picks, reasoning, settle
from ..analysis import flow, parlay_builder, supervisor
from ..analysis import today as today_rules
from ..analysis import target as reach
from ..db import get_db
from ..sources.basketball_data import importer as bb_importer
from ..sources.sportybet import parse, snippets

bp = Blueprint("basketball", __name__, url_prefix="/basketball")

RANKS = {"prob": "highest chance", "margin": "smallest market margin", "odds": "highest odds"}
DEFAULT_BET = "bb_winner|Winner (incl. OT): Home"


def _settled_calibration(con):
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


def _directory_with_outrights(con):
    """Return (top, cats, new_leagues_pairs, dir_saved, has_directory, n_leagues) for basketball."""
    d, dir_saved = store.directory(con, sport_id="sr:sport:2")
    top, cats = parse.parse_directory(d) if d else ([], [])
    new_ids = store.new_leagues(con, sport_id="sr:sport:2") if d else set()

    # Merge any outright tournaments (e.g. from outrightEvents?sportId=sr:sport:2) not already in directory
    out_tours, out_cats, out_saved = store.outrights_directory(con, "sr:sport:2")
    if out_cats:
        have_tids = {t["id"] for c in cats for t in c.get("tournaments", [])}
        cat_by_name = {c["name"]: c for c in cats}
        for oc in out_cats:
            missing_ts = [t for t in oc.get("tournaments", []) if t["id"] not in have_tids]
            if not missing_ts:
                continue
            if oc["name"] in cat_by_name:
                cat_by_name[oc["name"]]["tournaments"].extend(missing_ts)
            else:
                new_cat = {**oc, "tournaments": list(missing_ts)}
                cats.append(new_cat)
                cat_by_name[oc["name"]] = new_cat
            have_tids.update(t["id"] for t in missing_ts)
        if not dir_saved:
            dir_saved = out_saved

    new_pairs = [(c["name"], t) for c in cats for t in c.get("tournaments", []) if t["id"] in new_ids]
    n_leagues = sum(len(c.get("tournaments", [])) for c in cats)
    has_dir = bool(d or out_tours)
    return top, cats, new_pairs, dir_saved, has_dir, n_leagues


def _ticked(con, tids):
    _, cats, _, _, _, _ = _directory_with_outrights(con)
    names = {}
    for c in cats:
        for t in c.get("tournaments", []):
            names[t["id"]] = f'{c["name"]} {t["name"]}'
    known = store.KNOWN_BASKETBALL_LEAGUES
    return [(t, names.get(t) or known.get(t, t)) for t in dict.fromkeys(tids) if t]


@bp.get("/")
def index():
    if request.args.get("mode") == "screen":
        return screen()
    con = get_db()
    imported = store.imported_leagues(con, sport_id="sr:sport:2")
    start, end, start_ms, end_ms = day_range(request.args)
    chosen = request.args.getlist("tid") or [l["tournament_id"] for l in imported]
    fams = [f for f in request.args.getlist("fam") if f in basketball.FAMILIES] or ["lines", "totals"]
    z = request.args.get("zone", "low")
    lo, hi = picks.zone_range(z) or (num(request.args, "mino", 1.0), num(request.args, "maxo", 1000.0))
    dir_filter = request.args.get("dir", "all").strip()
    if dir_filter not in ("all", "no_unders", "no_extreme_under", "over"):
        dir_filter = "all"
    f = {
        "minp": num(request.args, "minp", 0),
        "maxp": num(request.args, "maxp", 100),
        "by": "return" if request.args.get("by") == "return" else "prob",
        "upcoming": request.args.get("upcoming", "1" if not request.args else "") == "1",
        "dir": dir_filter,
    }
    blocked = store.banned_ids(con)
    now = now_ms()
    goal = num(request.args, "todds", None)
    goal = min(max(goal, 1.01), 10000.0) if goal else None
    rows, scanned, no_pick, games = [], 0, 0, []
    listed = [
        g for g in store.list_events(con, start_ms, end_ms, chosen, sport_id="sr:sport:2")
        if not (f["upcoming"] and (g["start_ms"] or 0) < now)
    ]
    blocked |= store.ensure_picks(con, [g["event_id"] for g in listed])
    listed = [g for g in listed if g["event_id"] not in blocked]
    listed_ids = [g["event_id"] for g in listed]
    priced_by_game = store.load_picks(con, listed_ids, fams, f["minp"] / 100, f["maxp"] / 100, lo, hi)
    all_by_game = store.load_picks(con, listed_ids, basketball.FAMILIES) if listed_ids else {}
    steam = store.steam_map(con, listed_ids)
    consensus = store.consensus_counts(con, listed_ids)
    cal_adj = _settled_calibration(con)
    for g in listed:
        scanned += 1
        eid = g["event_id"]
        priced = priced_by_game[eid]
        if dir_filter == "no_unders":
            priced = {k: v for k, v in priced.items() if "Under" not in k}
        elif dir_filter == "no_extreme_under":
            priced = {k: v for k, v in priced.items() if "Under" not in k or "Total" not in k}
        elif dir_filter == "over":
            priced = {k: v for k, v in priced.items() if "Over" in k or "Under" not in k}
        sr_ctx = features.sportradar_match_context(con, g["home"], g["away"], sport_id="sr:sport:2", event_id=eid)
        ev_steam = {lbl: pct for (seid, lbl), pct in steam.items() if seid == eid}
        ev_cons = {pck: n for (ceid, _mkt, pck), n in consensus.items() if ceid == eid}
        ev_age = (((now / 1000.0) - g["saved_at"]) / 3600.0) if g.get("saved_at") else None
        mr = reasoning.reason_match(
            all_by_game.get(eid) or priced,
            sr_ctx=sr_ctx, start_ms=g.get("start_ms"), sport_id="sr:sport:2",
            steam_map=ev_steam, cal_adj=cal_adj, consensus_map=ev_cons,
            odds_age_hours=ev_age, event_id=eid, tournament=g.get("tournament"),
        )
        safe_priced = {k: v for k, v in priced.items() if not v.get("cond") and (mr["by_label"].get(k) or {}).get("verdict") != "AVOID"}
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
                              priced={best_lbl: safe_priced[best_lbl]}, sport_id="sr:sport:2")
        if not bp_:
            no_pick += 1
            continue
        bp_["reason"] = mr["by_label"].get(bp_["pick"])
        rows.append({
            **{k: g[k] for k in ("event_id", "home", "away", "tournament", "start_ms", "saved_at", "n_markets")},
            **bp_,
            "sr": sr_ctx,
        })

    target = num(request.args, "target", None)
    by_prob = f["by"] == "prob" or bool(target)
    rows.sort(key=lambda r: -(r["prob"] if by_prob else r["ret"]))
    picks.with_running_accumulator(rows)
    code = None
    if target and rows:
        for r in rows:
            r["beyond"] = r["acc_prob"] * 100 < target - 1e-9
        n = sum(1 for r in rows if not r["beyond"])
        code = {"n": n, "target": target, "row": rows[n - 1] if n else None, "next": rows[n] if n < len(rows) else None}

    best = None
    if goal:
        legs = reach.best_for_odds(games, goal)
        legs = sorted(legs or [], key=lambda l: -l["prob"])
        best = {
            "goal": goal,
            "legs": legs,
            "t": reach.totals(legs),
            "stacked": reach.totals(reach.stack_safest(games, goal)),
        }

    top, cats, new, dir_saved, has_dir, n_leagues = _directory_with_outrights(con)
    return render_template(
        "basketball/index.html",
        imported=imported,
        chosen=set(chosen),
        fams=fams,
        all_fams=basketball.FAMILIES,
        zones=picks.ZONES,
        zone=z,
        f=f,
        rows=rows,
        scanned=scanned,
        no_pick=no_pick,
        start=start,
        end=end,
        top=top,
        cats=cats,
        target="" if target is None else f"{target:g}",
        code=code,
        best=best,
        todds="" if goal is None else f"{goal:g}",
        show_all_url=url_for("basketball.index", **{k: request.args.getlist(k) for k in request.args if k != "tid"}),
        all_chosen=set(chosen) == {l["tournament_id"] for l in imported},
        league_only=sum(1 for r in rows if r["n_markets"] < 60),
        directory_snippet=snippets.basketball_directory_snippet(),
        has_directory=has_dir,
        dir_saved=dir_saved,
        new_leagues=new,
        n_leagues=n_leagues,
    )


def _bb_one_or_compatible(rows, one, noconf):
    if not one and not noconf:
        return rows, 0
    kept, by_game = [], {}
    for r in rows:
        mine = by_game.setdefault(r["event_id"], [])
        if one and mine:
            continue
        if noconf:
            res = basketball.classify_outcome(r["mid"], r["spec"], r["odesc"] or "", (r["home"], r["away"]))
            m = {"scope": res[2], "metric": res[3], "win": res[4], "push": res[5], "sport": "basketball"} if res else None
            if mine and m and any(basketball.relation(o["_m"], m) == "conflict" for o in mine if o.get("_m")):
                continue
            r["_m"] = m
        mine.append(r)
        kept.append(r)
    return kept, len(rows) - len(kept)


def screen():
    con = get_db()
    a = request.args
    imported = store.imported_leagues(con, sport_id="sr:sport:2")
    start, end, start_ms, end_ms = day_range(a)
    chosen = a.getlist("tid") or [l["tournament_id"] for l in imported]
    sent = a.get("sent") == "1"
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
    games = [
        g for g in store.list_events(con, start_ms, end_ms, chosen, sport_id="sr:sport:2")
        if not (upcoming and (g["start_ms"] or 0) < now)
    ]
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games])
    ids = [g["event_id"] for g in games if g["event_id"] not in blocked]

    types = store.bet_types(con, ids)
    have = {t["bkey"] for t in types}
    default_keys = [DEFAULT_BET] if DEFAULT_BET in have else ([types[0]["bkey"]] if types else [])
    keys = [k for k in a.getlist("bt") if k in have] or (default_keys if not sent else [])
    groups = []
    for cat, label in bettypes.CATS_BASKETBALL:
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
    order = {
        "prob": lambda r: (not r["reliable"], -(r["prob"] if r["reliable"] else 0), -r["odds"]),
        "margin": lambda r: (r["mkt_kept"] is None, r["mkt_kept"] if r["mkt_kept"] is not None else 0, -r["odds"]),
        "odds": lambda r: (-r["odds"], not r["reliable"]),
    }[rank]
    rows.sort(key=order)
    shown, dropped = _bb_one_or_compatible(rows, one, noconf)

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

    return render_template(
        "basketball/screen.html",
        imported=imported,
        chosen=set(chosen),
        all_chosen=set(chosen) == {l["tournament_id"] for l in imported},
        start=start,
        end=end,
        upcoming=upcoming,
        one=one,
        noconf=noconf,
        side=side,
        mino=mino,
        maxo=maxo,
        minp=minp,
        rank=rank,
        ranks=RANKS,
        goal=goal,
        max_legs=max_legs,
        groups=groups,
        keys=set(keys),
        rows=shown,
        dropped=dropped,
        n_games=len(ids),
        combos=combos,
        n_usable=n_usable,
        n_unreliable=sum(1 for r in shown if not r["reliable"]),
        zl=picks.ZONE_LABEL,
        cat_label=bettypes.CAT_LABEL_BASKETBALL,
        names={t["bkey"]: t["bname"] for t in types},
    )


def _sr_bb_singles_signal(sr_ctx: dict, label: str) -> float:
    """Bounded [-0.03, +0.03] sharp_score adjustment from Sportradar form_5 and standings for basketball."""
    if not sr_ctx:
        return 0.0
    h = sr_ctx.get("home") or {}
    a = sr_ctx.get("away") or {}
    h_st = h.get("standing") or {}
    a_st = a.get("standing") or {}
    low = (label or "").lower()
    adj = 0.0

    is_home = ": home" in low or "home (" in low or low.startswith("home total")
    is_away = ": away" in low or "away (" in low or low.startswith("away total")

    if is_home:
        if h.get("form_5") is not None:
            f5 = max(0.75, min(1.30, float(h["form_5"])))
            adj += (f5 - 1.0) * 0.06
        if h_st.get("pos_home") and a_st.get("pos_away"):
            if h_st["pos_home"] <= a_st["pos_away"] - 4:
                adj += 0.01
            elif h_st["pos_home"] >= a_st["pos_away"] + 6:
                adj -= 0.01
    elif is_away:
        if a.get("form_5") is not None:
            f5 = max(0.75, min(1.30, float(a["form_5"])))
            adj += (f5 - 1.0) * 0.06
        if a_st.get("pos_away") and h_st.get("pos_home"):
            if a_st["pos_away"] <= h_st["pos_home"] - 4:
                adj += 0.01
            elif a_st["pos_away"] >= h_st["pos_home"] + 6:
                adj -= 0.01

    return round(max(-0.03, min(0.03, adj)), 4)


@bp.get("/singles")
def singles():
    con = get_db()
    imported = store.imported_leagues(con, sport_id="sr:sport:2")
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)
    chosen = request.args.getlist("tid") or [l["tournament_id"] for l in imported]
    upcoming = request.args.get("upcoming", "1" if "start" not in request.args else "") == "1"
    now = now_ms()
    games = [
        g for g in store.list_events(con, start_ms, end_ms, chosen, sport_id="sr:sport:2")
        if not (upcoming and (g["start_ms"] or 0) < now)
    ]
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
    dir_filter = request.args.get("dir", "all").strip()
    one = request.args.get("one", "1") == "1"

    if zone == "low":
        mino, maxo = max(mino, 1.10), min(maxo, 1.50)
    elif zone == "medium":
        mino, maxo = max(mino, 1.50), min(maxo, 2.00)
    elif zone == "high":
        mino, maxo = max(mino, 2.00), maxo

    cfg = store.settings(con)
    bankroll = cfg.get("bankroll")
    user_kf = float(cfg.get("kelly_fraction") or 0.25)
    cand_limit = 5000 if (one or by in ("reasoned", "sharp")) else 200
    rows = store.value_singles(
        con, ids, mino=mino, maxo=maxo, minp=minp, min_ret=min_ret,
        family=fam or None, order_by="ret" if by in ("sharp", "reasoned") else by,
        direction=dir_filter, one_per_game=False, limit=cand_limit,
    )

    row_eids = list({r["event_id"] for r in rows})
    steam = store.steam_map(con, row_eids)
    consensus = store.consensus_counts(con, row_eids)
    cal_adj = _settled_calibration(con)
    all_picks_by_game = store.load_picks(con, row_eids, basketball.FAMILIES) if row_eids else {}
    sr_cache = {}
    mr_cache = {}

    bb_fits = {}
    if row_eids:
        store._id_table(con, row_eids)
        anchor_rows = con.execute("""
            SELECT p.event_id, p.label, p.prob, p.odds FROM picks p
            JOIN sel_ids s ON s.event_id = p.event_id
            WHERE p.prob_ok = 1 AND p.cond = 0
              AND p.family IN ('lines', 'totals')
        """).fetchall()
        by_eid = {}
        for ar in anchor_rows:
            by_eid.setdefault(ar["event_id"], []).append(dict(ar))
        for eid, plist in by_eid.items():
            bb_fits[eid] = basketball_model.fit_event(plist)

    for r in rows:
        r["sel"] = {"eventId": r["event_id"], "marketId": r["mid"], "specifier": r["spec"] or "", "outcomeId": r["oid"]}
        r["zone"] = picks.zone(r["odds"])
        r["margin"] = (1.0 - r["ret"]) * 100 if r.get("ret") is not None else None
        p = r["prob"]

        r["steam_pct"] = steam.get((r["event_id"], r["label"]))
        r["sharp_steam"] = r["steam_pct"] is not None and r["steam_pct"] <= -2.0 and (r.get("ret") or 0) >= 0.90
        fit = bb_fits.get(r["event_id"])
        r["bb_total"] = fit["mu_total"] if fit and fit.get("has_total") else None
        r["bb_spread"] = fit["fair_spread_home"] if fit and fit.get("has_margin") else None
        r["model_edge"] = basketball_model.edge_vs_model(fit, r["label"], p)
        mkt_part = r["label"].split(":", 1)[0] if ":" in r["label"] else r["label"]
        r["cal_edge"] = cal_adj.get(calibrate._market_family(mkt_part))
        r["consensus_n"] = _match_consensus(consensus, r)
        eid = r["event_id"]
        if eid not in sr_cache:
            sr_cache[eid] = features.sportradar_match_context(con, r["home"], r["away"], sport_id="sr:sport:2")
        sr_ctx = sr_cache[eid]
        r["sr"] = sr_ctx
        r["sr_signal"] = _sr_bb_singles_signal(sr_ctx, r["label"])

        if eid not in mr_cache:
            ev_steam = {lbl: pct for (seid, lbl), pct in steam.items() if seid == eid}
            ev_cons = {pck: n for (ceid, _mkt, pck), n in consensus.items() if ceid == eid}
            ev_age = (((now / 1000.0) - r["saved_at"]) / 3600.0) if r.get("saved_at") else None
            mr_cache[eid] = reasoning.reason_match(
                all_picks_by_game.get(eid) or {},
                sr_ctx=sr_ctx,
                start_ms=r.get("start_ms"),
                sport_id="sr:sport:2",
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
        r["reason"] = r_obj
        b = r["odds"]
        p = r["prob"]
        r_ev = r_obj["reasoned_ev"] if r_obj else ((p * b) + (r.get("push_prob") or 0.0) - 1.0)
        r["edge"] = r_ev * 100.0
        if r_obj and r_obj.get("kelly_frac", 0.0) > 0:
            kf_frac = devig.kelly_fraction(
                r_obj["reasoned_prob"], b, push_prob=r.get("push_prob") or 0.0,
                fraction=user_kf, max_kelly=0.05,
            )
            if r_obj["kelly_frac"] < devig.kelly_fraction(r_obj["reasoned_prob"], b, push_prob=r.get("push_prob") or 0.0, fraction=0.25, max_kelly=0.05) - 1e-6:
                kf_frac *= 0.5
        else:
            kf_frac = 0.0
        r["kelly_q"] = round(kf_frac * 100.0, 2)
        r["kelly_cash"] = (bankroll * kf_frac) if (bankroll and kf_frac > 0) else None

        score = (r.get("ret") or 0.9) * 0.85 + (r_obj["reasoned_ev"] * 1.2 if r_obj else 0.0)
        if r["sharp_steam"]:
            score += 0.04
        if r["model_edge"] is not None:
            score += max(-0.06, min(0.06, r["model_edge"] * 0.5))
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

    # Cap total Kelly exposure per event (Section 11)
    ev_kelly: dict[str, float] = {}
    for r in rows:
        ev_kelly[r["event_id"]] = ev_kelly.get(r["event_id"], 0.0) + r["kelly_q"]
    for r in rows:
        tot_ev_k = ev_kelly[r["event_id"]]
        if tot_ev_k > 5.0 and r["kelly_q"] > 0:
            scale = 5.0 / tot_ev_k
            r["kelly_q"] = round(r["kelly_q"] * scale, 2)
            if r["kelly_cash"] is not None:
                r["kelly_cash"] = r["kelly_cash"] * scale

    rows, waiting = today_rules.split_by_stats(con, rows)           # no decision on a game until its stats are in
    ai_note = supervisor.annotate_rows(con, rows, store.settings(con).get("mode", "safe"))
    return render_template(
        "basketball/singles.html",
        ai_note=ai_note,
        waiting=waiting,
        rows=rows,
        n_games=len(ids),
        start=start,
        end=end,
        upcoming=upcoming,
        imported=imported,
        chosen=set(chosen),
        all_chosen=set(chosen) == {l["tournament_id"] for l in imported},
        mino=mino,
        maxo=maxo,
        minp=minp * 100.0,
        min_ret=min_ret * 100.0,
        zones=picks.ZONES,
        zone=zone,
        bankroll=bankroll,
        fam=fam,
        by=by,
        dir=dir_filter,
        one=one,
        cal_warnings=[f for f, edge in cal_adj.items() if isinstance(edge, (int, float)) and edge < -0.01],
        show_all_url=url_for("basketball.singles", **{k: request.args.getlist(k) for k in request.args if k != "tid"}),
    )


@bp.get("/parlay")
def parlay():
    """The parlay builder now lives in Build a slip."""
    return redirect(url_for("simple.build", sport="bb"))


@bp.get("/games")
def games():
    con = get_db()
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)
    q = (request.args.get("q") or "").strip()
    leagues = store.imported_leagues(con, sport_id="sr:sport:2")
    tids = [t for t in request.args.getlist("tid") if t]
    rows = store.list_events(con, start_ms, end_ms, tournament_ids=tids or None, q=q or None, sport_id="sr:sport:2")
    partial = [(g["event_id"], f'{g["home"]} v {g["away"]}') for g in rows if g["n_markets"] < 60]
    results_map = store.results(con)
    now = now_ms()
    finished_unsettled = [
        (g["event_id"], f'{g["home"]} v {g["away"]}')
        for g in rows if (g["start_ms"] or 0) + settle.AFTER_KICKOFF_MS < now and g["event_id"] not in results_map
    ]
    return render_template(
        "basketball/games.html",
        games=rows,
        start=start,
        end=end,
        q=q,
        leagues=leagues,
        chosen=set(tids),
        snippet=snippets.events_snippet(partial[:40]) if partial else None,
        n_partial=len(partial),
        finished_snippet=snippets.events_snippet(finished_unsettled[:40]) if finished_unsettled else None,
        n_finished_unsettled=len(finished_unsettled),
        results_map=results_map,
    )


@bp.get("/steam")
def steam():
    con = get_db()
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)
    leagues = store.imported_leagues(con, sport_id="sr:sport:2")
    tids = [t for t in request.args.getlist("tid") if t]
    q_team = (request.args.get("q") or "").strip()
    direction = request.args.get("dir", "steam")
    if direction not in ("steam", "drift", "all"):
        direction = "steam"
    min_pct = num(request.args, "minpct", 2.0)

    now = now_ms()
    upcoming = request.args.get("upcoming", "1" if "start" not in request.args else "") == "1"
    rows = store.list_events(con, start_ms, end_ms, tournament_ids=tids or None, q=q_team or None, sport_id="sr:sport:2")
    if upcoming:
        rows = [g for g in rows if (g["start_ms"] or 0) >= now]
    ids = [g["event_id"] for g in rows]

    movers = store.steam_movers(con, ids, min_pct=min_pct, direction=direction, limit=100)
    for m in movers:
        m["sel"] = {"eventId": m["event_id"], "marketId": m["mid"], "specifier": m["spec"] or "", "outcomeId": m["oid"]}
        m["zone"] = picks.zone(m["odds"])
        m["prob_diff"] = (m["prob"] - (m["first_prob"] or m["prob"])) * 100.0 if m.get("prob") and m.get("first_prob") else None

    return render_template(
        "basketball/steam.html",
        movers=movers,
        start=start,
        end=end,
        leagues=leagues,
        chosen=set(tids),
        direction=direction,
        min_pct=min_pct,
        upcoming=upcoming,
        q=q_team,
        n_games=len(rows),
        zones=picks.ZONES,
        show_all_url=url_for("basketball.steam", start=start.isoformat(), end=end.isoformat(), dir=direction, minpct=min_pct),
    )


@bp.get("/fetch")
def fetch():
    """The console-code fallback was removed; the CodeMatch button does this."""
    return redirect(url_for("basketball.index"))


@bp.post("/queue")
def queue():
    from .bridge import make_job, _save
    con = get_db()
    leagues = _ticked(con, request.form.getlist("tid"))
    if not leagues:
        return jsonify(error="Tick at least one league first."), 400
    snip = snippets.basketball_leagues_snippet(leagues)
    label = leagues[0][1] if len(leagues) == 1 else f"{len(leagues)} basketball leagues"
    reqs = list(snip.requests)
    if request.form.get("other_sport") or not request.form.get("other_opt"):
        import time
        other = store.leagues_in_use(con, "sr:sport:1", int(time.time() * 1000))
        if other:
            reqs += snippets.leagues_snippet(other).requests
            label += f" + {len(other)} football league{'s' if len(other) != 1 else ''}"
    job = make_job(con, label, reqs)
    if job:
        job["league_import"] = True
        job["redirect_to"] = url_for("basketball.singles")
        _save(con, job)
    return jsonify(id=job["id"], n=len(job["requests"]))


@bp.post("/directory/queue")
def queue_directory():
    from .bridge import make_job
    job = make_job(get_db(), "the basketball league list", snippets.basketball_directory_snippet().requests)
    return jsonify(id=job["id"], n=len(job["requests"]))


@bp.post("/delete")
def delete():
    store.delete_league(get_db(), request.form.get("tid", ""))
    return redirect(url_for("basketball.index"))


def _bb_loaded_summary(con):
    return con.execute(
        """SELECT league_code, season, COUNT(*) AS n,
                  MIN(match_date) AS first_date, MAX(match_date) AS last_date
           FROM historical_bb_matches
           GROUP BY league_code, season
           ORDER BY season DESC, league_code ASC"""
    ).fetchall()


def _bb_loaded_leagues(con):
    return [
        r["league_code"]
        for r in con.execute("SELECT DISTINCT league_code FROM historical_bb_matches ORDER BY league_code").fetchall()
    ]


@bp.get("/models")
def models(msgs=()):
    """Independent Basketball Models (ORtg/DRtg + MOV Elo + B2B Fatigue) & Walk-Forward Backtest."""
    import datetime
    con = get_db()
    summary = _bb_loaded_summary(con)
    leagues = _bb_loaded_leagues(con)

    bt_league = (request.args.get("league") or (leagues[0] if leagues else "NBA")).strip()
    try:
        warmup = max(5, min(200, int(request.args.get("warmup") or 20)))
    except ValueError:
        warmup = 20
    try:
        min_ev = max(0.0, min(50.0, float(request.args.get("min_ev") or 3.0)))
    except ValueError:
        min_ev = 3.0

    report = None
    if bt_league and bt_league in leagues:
        report = bb_backtest.run_backtest(con, bt_league, warmup=warmup, min_ev=min_ev / 100.0)
    proven_only = request.args.get("proven_only") == "1"
    ignore_injuries = request.args.get("ignore_injuries") == "1"
    has_dates = bool(request.args.get("start") or request.args.get("end") or request.args.get("date"))
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)

    ev_rows = []
    if leagues:
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        cur_ms = now_ms()
        if has_dates:
            upcoming = con.execute(
                """SELECT e.event_id, e.tournament_id, e.home, e.away, e.tournament, e.start_ms, e.saved_at
                   FROM events e
                   WHERE e.sport_id = 'sr:sport:2' AND e.start_ms >= ? AND e.start_ms < ?
                   ORDER BY e.start_ms ASC LIMIT 80""",
                (max(start_ms, cur_ms), end_ms),
            ).fetchall()
        else:
            upcoming = con.execute(
                """SELECT e.event_id, e.tournament_id, e.home, e.away, e.tournament, e.start_ms, e.saved_at
                   FROM events e
                   WHERE e.sport_id = 'sr:sport:2' AND (e.start_ms IS NULL OR e.start_ms >= ?)
                   ORDER BY e.start_ms ASC LIMIT 80""",
                (cur_ms,),
            ).fetchall()

        team_league = {}
        for r in con.execute("SELECT DISTINCT home_team, league_code FROM historical_bb_matches").fetchall():
            team_league.setdefault(r["home_team"], r["league_code"])

        ev_ids = [u["event_id"] for u in upcoming]
        steam = store.steam_map(con, ev_ids) if ev_ids else {}
        picks_by_ev: dict[str, list] = {}
        if ev_ids:
            p_rows = con.execute(
                f"""SELECT event_id, label, odds, prob, mid, spec FROM picks
                    WHERE event_id IN ({','.join('?' for _ in ev_ids)})
                      AND prob_ok = 1 AND cond = 0 AND family IN ('lines', 'totals')""",
                ev_ids,
            ).fetchall()
            for pr in p_rows:
                picks_by_ev.setdefault(pr["event_id"], []).append(dict(pr))

        rm_cache = {}
        er_cache = {}
        ha_cache = {}
        lg_proven_cache = {}
        inj_cache = {}
        for u in upcoming:
            h = features.normalize_team(u["home"], con, sport_id="sr:sport:2")
            a = features.normalize_team(u["away"], con, sport_id="sr:sport:2")
            lg = team_league.get(h) or team_league.get(a) or bb_importer.TOURNAMENT_TO_BB_LEAGUE.get(u["tournament_id"])
            if not lg or lg not in leagues:
                continue
            plist = picks_by_ev.get(u["event_id"], [])
            if not plist:
                continue

            ml_h = next((p["odds"] for p in plist if p["label"] == "Winner (incl. OT): Home"), None)
            ml_a = next((p["odds"] for p in plist if p["label"] == "Winner (incl. OT): Away"), None)

            # Pick balanced main spread & main total closest to 50% implied prob
            spread_cands = [p for p in plist if p["label"].startswith("Handicap (incl. OT): Home (")]
            spread_line = odds_sp_h = odds_sp_a = None
            if spread_cands:
                best_sp = min(spread_cands, key=lambda p: abs((p["prob"] or 0.5) - 0.5))
                try:
                    raw_l = best_sp["label"].rsplit("(", 1)[1].rstrip(")")
                    spread_line = float(raw_l)
                    away_lbl = f"Handicap (incl. OT): Away ({-spread_line:+g})"
                    away_sp = next((p for p in plist if p["label"] == away_lbl), None)
                    if not away_sp:
                        # Handle formatting like +5.5 vs 5.5
                        away_sp = next(
                            (p for p in plist if p["label"].startswith("Handicap (incl. OT): Away (") and p["spec"] == best_sp["spec"]),
                            None,
                        )
                    if away_sp:
                        odds_sp_h, odds_sp_a = best_sp["odds"], away_sp["odds"]
                except (IndexError, ValueError):
                    spread_line = None

            tot_cands = [p for p in plist if p["label"].startswith("Total (incl. OT): Over ")]
            total_line = odds_ov = odds_un = None
            if tot_cands:
                best_tot = min(tot_cands, key=lambda p: abs((p["prob"] or 0.5) - 0.5))
                try:
                    l_str = best_tot["label"].split("Over ", 1)[1]
                    total_line = float(l_str)
                    un_p = next((p for p in plist if p["label"] == f"Total (incl. OT): Under {l_str}"), None)
                    if un_p:
                        odds_ov, odds_un = best_tot["odds"], un_p["odds"]
                except (IndexError, ValueError):
                    total_line = None

            if lg not in rm_cache:
                rm_cache[lg] = bb_rating.fit_league_model(con, lg, today)
                er_cache[lg] = bb_elo.compute_ratings(con, lg, today)
                ha_cache[lg] = bb_elo.estimate_home_adv(con, lg, today)
                bt_lg = report if (lg == bt_league and report) else bb_backtest.run_backtest(con, lg, warmup=warmup, min_ev=min_ev / 100.0)
                lg_proven_cache[lg] = {
                    "proven": bool(bt_lg and bt_lg.get("n_eval", 0) >= 30 and bt_lg.get("verdict") == "beats_market"),
                    "w": (bt_lg or {}).get("v5_primary_weight", 0.60),
                    "temp": (bt_lg or {}).get("v5_temp", 1.0),
                }
                inj_cache[lg] = bb_importer.injuries_for_league(con, lg)

            eid = u["event_id"]
            lg_meta = lg_proven_cache[lg]
            odds_age_hours = (((cur_ms / 1000.0) - u["saved_at"]) / 3600.0) if u["saved_at"] else None
            sr_ctx = features.sportradar_match_context(con, u["home"], u["away"], sport_id="sr:sport:2")
            ev_steam = {lbl: steam.get((eid, lbl)) for (seid, lbl) in steam if seid == eid}
            inj_map = inj_cache[lg]
            h_inj = inj_map.get(h, [])
            a_inj = inj_map.get(a, [])
            has_inj = bool((h_inj or a_inj) and not ignore_injuries)

            ev_eval = bb_backtest.evaluate_match(
                con, lg, h, a, today,
                odds_h=ml_h, odds_a=ml_a,
                spread_line=spread_line, odds_spread_h=odds_sp_h, odds_spread_a=odds_sp_a,
                total_line=total_line, odds_over=odds_ov, odds_under=odds_un,
                rating_model=rm_cache[lg], elo_ratings=er_cache[lg], home_adv=ha_cache[lg],
                odds_age_hours=odds_age_hours,
                home_form5=sr_ctx["home"].get("form_5"), away_form5=sr_ctx["away"].get("form_5"),
                home_standing=sr_ctx["home"].get("standing"), away_standing=sr_ctx["away"].get("standing"),
                rating_weight=lg_meta["w"],
                temp=lg_meta["temp"],
                steam_by_pick=ev_steam,
                league_proven=lg_meta["proven"],
                odds_window=(1.25, 4.00),
                injury_flag=has_inj,
            )
            if not ev_eval:
                continue
            for pick_lbl, sel_res in ev_eval["selections"].items():
                if sel_res["ev"] > 0 and (not proven_only or sel_res["is_value"]):
                    ev_rows.append({
                        "event_id": eid,
                        "match": f'{u["home"]} v {u["away"]}',
                        "tournament": u["tournament"],
                        "start_ms": u["start_ms"],
                        "league_code": lg,
                        "pick": pick_lbl,
                        "sr": sr_ctx,
                        "home_ctx": ev_eval["home_ctx"],
                        "away_ctx": ev_eval["away_ctx"],
                        "fair_spread_home": ev_eval["fair_spread_home"],
                        "exp_total": ev_eval["exp_total"],
                        "home_injuries": h_inj,
                        "away_injuries": a_inj,
                        **sel_res,
                    })
        ev_rows.sort(key=lambda r: (-r["is_value"], -r["adj_ev"], -r["ev"]))
        ev_rows = reasoning.dedupe_by_game(ev_rows)

    return render_template(
        "basketball/models.html",
        msgs=msgs,
        leagues_map=bb_importer.BB_LEAGUES,
        summary=summary,
        loaded_leagues=leagues,
        bt_league=bt_league,
        warmup=warmup,
        min_ev=min_ev,
        proven_only=proven_only,
        ignore_injuries=ignore_injuries,
        report=report,
        ev_rows=ev_rows,
        start=start,
        end=end,
        all_dates=not has_dates,
    )


@bp.post("/models/upload")
def models_upload():
    con = get_db()
    league_code = (request.form.get("league_code") or "NBA").strip()
    season = (request.form.get("season") or "2526").strip()
    f = request.files.get("file")
    text = f.read().decode("utf-8", errors="replace") if (f and f.filename) else (request.form.get("csv_text") or "")
    if not text.strip():
        return models(msgs=[(False, "Provide a CSV file or paste CSV data.")])
    n = bb_importer.import_csv_text(con, text, league_code, season)
    if n == 0:
        return models(msgs=[(False, "No valid basketball match rows found in that CSV.")])
    return models(msgs=[(True, f"Imported {n} historical basketball matches for {league_code} ({season}).")])


@bp.post("/models/sync-stats")
def models_sync_stats():
    con = get_db()
    sb_n = bb_importer.sync_settled_events(con)
    league_code = (request.form.get("league_code") or "NBA").strip()
    try:
        days_back = max(3, min(120, int(request.form.get("days_back") or 30)))
    except ValueError:
        days_back = 30
    espn_n = 0
    err = None
    entry = bb_importer.BB_LEAGUES.get(league_code)
    if entry and entry[0]:
        try:
            espn_n = bb_importer.fetch_recent(con, league_code=league_code, days_back=days_back)
        except Exception as exc:
            err = str(exc)
        try:
            bb_importer.fetch_injuries(con, league_code=league_code)
        except Exception:
            pass
    msgs = [(True, f"Synced {sb_n} settled SportyBet basketball results and {espn_n} ESPN games ({league_code}).")]
    if err:
        msgs.append((False, f"ESPN fetch note: {err}"))
    return models(msgs=msgs)


@bp.get("/<path:tid>")
def league(tid):
    con = get_db()
    has_dates = bool(request.args.get("start") or request.args.get("end") or request.args.get("date"))
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)
    games = store.list_events(
        con,
        start_ms=start_ms if has_dates else None,
        end_ms=end_ms if has_dates else None,
        tournament_ids=[tid],
        sport_id="sr:sport:2",
    )
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games])
    games = [g for g in games if g["event_id"] not in blocked]
    now = now_ms()
    upcoming = [g for g in games if (g["start_ms"] or 0) >= now]
    ids = [g["event_id"] for g in games]
    priced_lines = store.load_picks(con, ids, ["lines"])
    priced_totals = store.load_picks(con, ids, ["totals"])
    present = store.families_of(con, ids)
    for g in games:
        combined = {**priced_lines[g["event_id"]], **priced_totals[g["event_id"]]}
        g.update(
            basketball.headline(None, combined),
            fams={f: f in present.get(g["event_id"], ()) for f in basketball.FAMILIES},
        )
    name = games[0]["tournament"] if games else store.KNOWN_BASKETBALL_LEAGUES.get(tid, tid)
    if games and games[0].get("category"):
        name = f'{games[0]["category"]} {name}'
    partial = [(g["event_id"], f'{g["home"]} v {g["away"]}') for g in upcoming if g["n_markets"] < 60]
    return render_template(
        "basketball/league.html",
        tid=tid,
        name=name,
        games=games,
        n_upcoming=len(upcoming),
        start=start,
        end=end,
        all_dates=not has_dates,
        league_snippet=snippets.basketball_leagues_snippet([(tid, name)]),
        games_snippet=snippets.events_snippet(partial) if partial else None,
        n_partial=len(partial),
        saved=max((g["saved_at"] for g in games), default=None),
    )
