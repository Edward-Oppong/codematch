"""Models & Backtest: historical CSV ingestion, walk-forward backtesting, and independent EV scanning."""
from flask import Blueprint, redirect, render_template, request, url_for

from ..analysis import backtest, dc_model, devig, elo, features, markets, reasoning, value
from ..db import get_db
from ..sources.espn import importer as espn_importer
from ..sources.football_data import importer

bp = Blueprint("models", __name__, url_prefix="/models")


def _loaded_summary(con):
    return con.execute(
        """SELECT league_code, season, COUNT(*) AS n,
                  MIN(match_date) AS first_date, MAX(match_date) AS last_date
           FROM historical_matches
           GROUP BY league_code, season
           ORDER BY season DESC, league_code ASC"""
    ).fetchall()


def _loaded_leagues(con):
    return [
        r["league_code"]
        for r in con.execute("SELECT DISTINCT league_code FROM historical_matches ORDER BY league_code").fetchall()
    ]


@bp.get("/")
def index(msgs=()):
    con = get_db()
    summary = _loaded_summary(con)
    leagues = _loaded_leagues(con)

    bt_league = (request.args.get("league") or (leagues[0] if leagues else "")).strip()
    try:
        warmup = max(5, min(200, int(request.args.get("warmup") or 30)))
    except ValueError:
        warmup = 30
    try:
        min_ev = max(0.0, min(50.0, float(request.args.get("min_ev") or 3.0)))
    except ValueError:
        min_ev = 3.0

    report = None
    if bt_league and bt_league in leagues:
        report = backtest.run_backtest(con, bt_league, warmup=warmup, min_ev=min_ev / 100.0)

    proven_only = request.args.get("proven_only") == "1"

    # Scan upcoming SportyBet events (both historical DC/Elo EV when loaded, and SportyBet-native Reasoning)
    import datetime
    from .. import store
    from . import day_range, now_ms
    from .leagues import _settled_calibration

    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    cur_ms = now_ms()
    has_dates = bool(request.args.get("start") or request.args.get("end") or request.args.get("date"))
    start, end, start_ms, end_ms = day_range(request.args, default_days=7)
    if has_dates:
        upcoming = con.execute(
            """SELECT e.event_id, e.home, e.away, e.tournament, e.start_ms, e.saved_at
               FROM events e
               WHERE e.start_ms >= ? AND e.start_ms < ?
                 AND (e.sport_id = 'sr:sport:1' OR e.sport_id IS NULL)
               ORDER BY e.start_ms ASC LIMIT 80""",
            (max(start_ms, cur_ms), end_ms),
        ).fetchall()
    else:
        upcoming = con.execute(
            """SELECT e.event_id, e.home, e.away, e.tournament, e.start_ms, e.saved_at
               FROM events e
               WHERE (e.start_ms IS NULL OR e.start_ms >= ?)
                 AND (e.sport_id = 'sr:sport:1' OR e.sport_id IS NULL)
               ORDER BY e.start_ms ASC LIMIT 80""",
            (cur_ms,),
        ).fetchall()
    ev_ids = [u["event_id"] for u in upcoming]
    if ev_ids:
        store.ensure_picks(con, ev_ids[:40])
    steam = store.steam_map(con, ev_ids) if ev_ids else {}
    consensus = store.consensus_counts(con, ev_ids) if ev_ids else {}
    cal_adj = _settled_calibration(con)
    sr_cache = {}
    all_picks_by_ev = store.load_picks(con, ev_ids[:40], markets.MAIN_FAMILIES) if ev_ids else {}
    mr_cache = {}

    ev_rows = []
    if leagues and upcoming:
        # Cache models and walk-forward proven flags by league_code
        dc_cache = {}
        el_cache = {}
        lg_proven_cache = {}
        team_league = {}
        for r in con.execute("SELECT DISTINCT home_team, league_code FROM historical_matches").fetchall():
            team_league.setdefault(r["home_team"], r["league_code"])

        # Batch-load 1X2, O/U 2.5, BTTS odds
        target_labels = (
            "1X2: Home", "1X2: Draw", "1X2: Away",
            "Total: Over 2.5", "Total: Under 2.5",
            "BTTS: Yes", "BTTS: No",
        )
        odds_by_ev: dict[str, dict[str, float]] = {}
        if ev_ids:
            p_rows = con.execute(
                f"""SELECT event_id, label, odds FROM picks
                    WHERE event_id IN ({','.join('?' for _ in ev_ids)})
                      AND label IN ({','.join('?' for _ in target_labels)})""",
                (*ev_ids, *target_labels),
            ).fetchall()
            for pr in p_rows:
                odds_by_ev.setdefault(pr["event_id"], {})[pr["label"]] = pr["odds"]

        for u in upcoming:
            h = features.normalize_team(u["home"], con, sport_id="sr:sport:1")
            a = features.normalize_team(u["away"], con, sport_id="sr:sport:1")
            lg = team_league.get(h) or team_league.get(a)
            if not lg:
                continue
            odds_map = odds_by_ev.get(u["event_id"], {})
            oh, od, oa = odds_map.get("1X2: Home"), odds_map.get("1X2: Draw"), odds_map.get("1X2: Away")
            if not (oh and od and oa):
                continue
            if lg not in dc_cache:
                dc_cache[lg] = dc_model.fit_league_model(con, lg, today)
                el_cache[lg] = elo.compute_ratings(con, lg, today)
                bt_lg = report if (lg == bt_league and report) else backtest.run_backtest(con, lg, warmup=warmup, min_ev=min_ev / 100.0)
                lg_proven_cache[lg] = {
                    "proven": bool(bt_lg and bt_lg.get("n_eval", 0) >= 30 and bt_lg.get("verdict") == "beats_market"),
                    "w": (bt_lg or {}).get("v5_primary_weight", 0.65),
                    "temp": (bt_lg or {}).get("v5_temp", 1.0),
                }
            lg_meta = lg_proven_cache[lg]
            is_proven = lg_meta["proven"]
            odds_age_hours = (((cur_ms / 1000.0) - u["saved_at"]) / 3600.0) if u["saved_at"] else None
            eid = u["event_id"]
            if eid not in sr_cache:
                sr_cache[eid] = features.sportradar_match_context(con, u["home"], u["away"], sport_id="sr:sport:1", event_id=eid)
            sr_ctx = sr_cache[eid]
            h_form5 = sr_ctx["home"].get("form_5")
            a_form5 = sr_ctx["away"].get("form_5")
            h_stand = sr_ctx["home"].get("standing")
            a_stand = sr_ctx["away"].get("standing")
            ev_eval = value.evaluate_match_1x2(
                con, lg, h, a, today, oh, od, oa,
                dc_model_obj=dc_cache[lg], elo_ratings=el_cache[lg],
                odds_age_hours=odds_age_hours,
                home_form5=h_form5, away_form5=a_form5,
                home_standing=h_stand, away_standing=a_stand,
                steam_by_side={
                    "Home": steam.get((eid, "1X2: Home")),
                    "Draw": steam.get((eid, "1X2: Draw")),
                    "Away": steam.get((eid, "1X2: Away")),
                },
                league_proven=is_proven,
                odds_window=(1.25, 4.00),
                dc_weight=lg_meta["w"],
                temp=lg_meta["temp"],
            )
            if not ev_eval:
                continue
            if eid not in mr_cache and eid in all_picks_by_ev:
                dc_fit_ev = dc_model.predict_fit(
                    dc_cache[lg], h, a, con=con,
                    home_rest=ev_eval.get("home_rest"), away_rest=ev_eval.get("away_rest"),
                    home_form5=h_form5, away_form5=a_form5,
                    home_standing=h_stand, away_standing=a_stand,
                ) if dc_cache[lg] else None
                ev_steam = {lbl: pct for (seid, lbl), pct in steam.items() if seid == eid}
                ev_cons = {pck: n for (ceid, _mkt, pck), n in consensus.items() if ceid == eid}
                mr_cache[eid] = reasoning.reason_match(
                    all_picks_by_ev.get(eid) or {}, sr_ctx=sr_ctx, start_ms=u["start_ms"],
                    sport_id="sr:sport:1", steam_map=ev_steam, cal_adj=cal_adj,
                    consensus_map=ev_cons, odds_age_hours=odds_age_hours,
                    dc_fit=dc_fit_ev, event_id=eid,
                )
            mr_ev = mr_cache.get(eid)
            for side in ("Home", "Draw", "Away"):
                s = ev_eval[side]
                lbl_1x2 = f"1X2: {side}"
                if s and s["ev"] > 0 and (not proven_only or s["is_value"]):
                    ev_rows.append({
                        "event_id": eid,
                        "match": f'{u["home"]} v {u["away"]}',
                        "tournament": u["tournament"],
                        "start_ms": u["start_ms"],
                        "league_code": lg,
                        "pick": lbl_1x2,
                        "sr": sr_ctx,
                        "reason": (mr_ev["by_label"].get(lbl_1x2) if mr_ev else None),
                        **s,
                    })
            # Also evaluate O/U 2.5 and BTTS via independent Dixon-Coles (with rest-day + form adjustment)
            if dc_cache[lg]:
                for lbl_a, lbl_b in (("Total: Over 2.5", "Total: Under 2.5"), ("BTTS: Yes", "BTTS: No")):
                    oa_, ob_ = odds_map.get(lbl_a), odds_map.get(lbl_b)
                    if oa_ and ob_ and oa_ > 1.0 and ob_ > 1.0:
                        fair_pair = devig.normalize((oa_, ob_), method="smart")
                        for (lbl, o_val), mkt_p in zip(((lbl_a, oa_), (lbl_b, ob_)), fair_pair):
                            mp = dc_model.predict_label(
                                dc_cache[lg], h, a, lbl, con=con,
                                home_rest=ev_eval.get("home_rest"), away_rest=ev_eval.get("away_rest"),
                                home_form5=h_form5, away_form5=a_form5,
                                home_standing=h_stand, away_standing=a_stand,
                            )
                            s = value.evaluate_selection(
                                mp, o_val, mkt_p, ev_eval["sample_n"],
                                odds_age_hours=odds_age_hours,
                                steam_pct=steam.get((eid, lbl)),
                                league_proven=is_proven,
                                odds_window=(1.25, 4.00),
                            )
                            if s and s["ev"] > 0 and (not proven_only or s["is_value"]):
                                ev_rows.append({
                                    "event_id": eid,
                                    "match": f'{u["home"]} v {u["away"]}',
                                    "tournament": u["tournament"],
                                    "start_ms": u["start_ms"],
                                    "league_code": lg,
                                    "pick": lbl,
                                    "sr": sr_ctx,
                                    "reason": (mr_ev["by_label"].get(lbl) if mr_ev else None),
                                    **s,
                                })
        ev_rows.sort(key=lambda r: (-r["is_value"], -r["adj_ev"], -r["ev"]))
        ev_rows = reasoning.dedupe_by_game(ev_rows)

    # SportyBet-Native Reasoned Picks (works purely on pulled SportyBet odds + Sportradar stats, no CSV needed)
    # Exclude games already shown in ev_rows and emit at most 1 best pick per match
    seen_ev_ids = {r["event_id"] for r in ev_rows}
    seen_ev_matches = {reasoning._game_identity(r) for r in ev_rows if reasoning._game_identity(r)}
    sb_rows = []
    for u in upcoming[:40]:
        eid = u["event_id"]
        if eid in seen_ev_ids:
            continue
        priced = all_picks_by_ev.get(eid)
        if not priced:
            continue
        if eid not in sr_cache:
            sr_cache[eid] = features.sportradar_match_context(con, u["home"], u["away"], sport_id="sr:sport:1", event_id=eid)
        if eid not in mr_cache:
            odds_age_hours = (((cur_ms / 1000.0) - u["saved_at"]) / 3600.0) if u["saved_at"] else None
            ev_steam = {lbl: pct for (seid, lbl), pct in steam.items() if seid == eid}
            ev_cons = {pck: n for (ceid, _mkt, pck), n in consensus.items() if ceid == eid}
            mr_cache[eid] = reasoning.reason_match(
                priced, sr_ctx=sr_cache[eid], start_ms=u["start_ms"], sport_id="sr:sport:1",
                steam_map=ev_steam, cal_adj=cal_adj, consensus_map=ev_cons,
                odds_age_hours=odds_age_hours, event_id=eid, tournament=u["tournament"],
            )
        mr = mr_cache[eid]
        strong_or_good = [r for r in mr["top_picks"] if r["verdict"] in ("STRONG", "GOOD") and r["odds"] >= 1.25][:1]
        chosen_picks = strong_or_good or [r for r in mr["top_picks"] if r["verdict"] != "AVOID" and r["odds"] >= 1.25][:1]
        for r in chosen_picks:
            sb_rows.append({
                "event_id": eid,
                "match": f'{u["home"]} v {u["away"]}',
                "tournament": u["tournament"],
                "start_ms": u["start_ms"],
                "sr": sr_cache[eid],
                "ctx": mr["ctx"],
                **r,
            })
    sb_rows.sort(key=lambda r: (-r["reasoned_score"], -r["reasoned_ev"]))
    sb_rows = reasoning.dedupe_by_game(sb_rows, seen_ids=seen_ev_ids, seen_matches=seen_ev_matches, limit=40)

    return render_template(
        "models/index.html",
        msgs=msgs,
        leagues_map=importer.LEAGUES,
        summary=summary,
        loaded_leagues=leagues,
        bt_league=bt_league,
        warmup=warmup,
        min_ev=min_ev,
        proven_only=proven_only,
        report=report,
        ev_rows=ev_rows,
        sb_rows=sb_rows[:40],
        start=start,
        end=end,
        all_dates=not has_dates,
    )


@bp.post("/fetch")
def fetch():
    con = get_db()
    league_code = (request.form.get("league_code") or "E0").strip()
    season = (request.form.get("season") or "2425").strip()
    try:
        n = importer.fetch_and_import(con, league_code, season)
        if n == 0:
            return redirect(url_for("models.index", league=league_code))
        return index(msgs=[(True, f"Imported {n} historical matches for {league_code} ({season}).")])
    except Exception as exc:
        return index(msgs=[(False, f"Could not fetch {league_code} ({season}): {exc}")])


@bp.post("/upload")
def upload():
    con = get_db()
    league_code = (request.form.get("league_code") or "E0").strip()
    season = (request.form.get("season") or "2425").strip()
    f = request.files.get("file")
    text = ""
    if f and f.filename:
        text = f.read().decode("utf-8", errors="replace")
    else:
        text = request.form.get("csv_text") or ""
    if not text.strip():
        return index(msgs=[(False, "Provide a CSV file or paste CSV data.")])
    n = importer.import_csv_text(con, text, league_code, season)
    if n == 0:
        return index(msgs=[(False, "No valid match rows found in that CSV.")])
    return index(msgs=[(True, f"Imported {n} historical matches for {league_code} ({season}).")])


@bp.post("/sync-stats")
def sync_stats():
    con = get_db()
    sb_n = importer.sync_settled_events(con)
    league_code = (request.form.get("league_code") or "E0").strip()
    espn_n = 0
    err = None
    if league_code in espn_importer.ESPN_LEAGUES:
        try:
            espn_n = espn_importer.fetch_recent(con, league_code=league_code, days_back=14)
        except Exception as exc:
            err = str(exc)
    msgs = [(True, f"Synced {sb_n} settled SportyBet results and {espn_n} ESPN boxscore matches ({league_code}).")]
    if err:
        msgs.append((False, f"ESPN fetch note: {err}"))
    return index(msgs=msgs)
