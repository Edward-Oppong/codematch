"""Chronological Walk-Forward Backtester & Independent EV Evaluator for Basketball."""
from __future__ import annotations

import math

from . import basketball_model, bb_elo, bb_features, bb_rating, devig, features, v5_cal, value

_BB_BT_CACHE: dict[tuple, dict] = {}


def _devig_2way(oa: float | None, ob: float | None) -> tuple[float, float] | None:
    if oa and ob and oa > 1.0 and ob > 1.0:
        p = devig.normalize((oa, ob), method="smart")
        return p[0], p[1]
    return None


def _brier_2way(p_home: float, home_won: int) -> float:
    return (p_home - home_won) ** 2


def _logloss_2way(p_home: float, home_won: int) -> float:
    p = p_home if home_won else (1.0 - p_home)
    return -math.log(max(1e-6, min(1.0 - 1e-6, p)))


def evaluate_match(
    con,
    league_code: str,
    home_team: str,
    away_team: str,
    match_date: str,
    odds_h: float | None = None,
    odds_a: float | None = None,
    spread_line: float | None = None,
    odds_spread_h: float | None = None,
    odds_spread_a: float | None = None,
    total_line: float | None = None,
    odds_over: float | None = None,
    odds_under: float | None = None,
    rating_model: dict | None = None,
    elo_ratings: dict[str, float] | None = None,
    home_adv: float | None = None,
    odds_age_hours: float | None = None,
    home_form5: float | None = None,
    away_form5: float | None = None,
    home_standing: dict | None = None,
    away_standing: dict | None = None,
    rating_weight: float = 0.60,
    temp: float = 1.0,
    steam_by_pick: dict[str, float | None] | None = None,
    league_proven: bool = True,
    odds_window: tuple[float, float] = (1.15, 6.0),
    injury_flag: bool = False,
) -> dict | None:
    """Predict Moneyline, Spread, and Total independently and evaluate EV vs SportyBet odds."""
    rm = rating_model if rating_model is not None else bb_rating.fit_league_model(con, league_code, match_date)
    er = elo_ratings if elo_ratings is not None else bb_elo.compute_ratings(con, league_code, match_date)
    if not rm and not er:
        return None

    h_ctx = bb_features.team_schedule_context(con, home_team, match_date, is_away=False, league_code=league_code)
    a_ctx = bb_features.team_schedule_context(con, away_team, match_date, is_away=True, league_code=league_code)
    sample_n = min(h_ctx["played"], a_ctx["played"])

    eff_pred = bb_rating.predict_match(
        rm, home_team, away_team, con=con,
        home_ctx=h_ctx, away_ctx=a_ctx,
        home_form5=home_form5, away_form5=away_form5,
        home_standing=home_standing, away_standing=away_standing,
    ) if rm else None

    h_adv = home_adv if home_adv is not None else bb_elo.estimate_home_adv(con, league_code, match_date)
    sig_d = eff_pred["sigma_diff"] if eff_pred else 12.0
    sig_t = eff_pred["sigma_total"] if eff_pred else 17.5
    elo_pred = bb_elo.predict_match(
        er, home_team, away_team, con=con, home_adv=h_adv,
        home_fatigue=h_ctx["fatigue_pts"], away_fatigue=a_ctx["fatigue_pts"], sigma_diff=sig_d,
    ) if er else None

    if eff_pred and elo_pred:
        w = max(0.0, min(1.0, rating_weight))
        p_home = w * eff_pred["p_home"] + (1.0 - w) * elo_pred["p_home"]
        exp_diff = w * eff_pred["exp_diff"] + (1.0 - w) * elo_pred["exp_diff"]
    elif eff_pred:
        p_home, exp_diff = eff_pred["p_home"], eff_pred["exp_diff"]
    else:
        p_home, exp_diff = elo_pred["p_home"], elo_pred["exp_diff"]

    p_home = min(max(p_home, 0.01), 0.99)
    p_away = 1.0 - p_home
    if abs(temp - 1.0) > 1e-6:
        p_home, p_away = v5_cal.apply_temp_scale((p_home, p_away), temp)
        p_home = min(max(p_home, 0.01), 0.99)
        p_away = 1.0 - p_home
        exp_diff = sig_d * basketball_model.norm_ppf(p_home)
    exp_total = eff_pred["exp_total"] if eff_pred else None

    selections = {}
    sm = steam_by_pick or {}
    mkt_ml = _devig_2way(odds_h, odds_a)
    if mkt_ml:
        l_h, l_a = "Winner (incl. OT): Home", "Winner (incl. OT): Away"
        selections[l_h] = value.evaluate_selection(
            p_home, odds_h, mkt_ml[0], sample_n, odds_age_hours=odds_age_hours,
            steam_pct=sm.get(l_h), league_proven=league_proven, odds_window=odds_window, injury_flag=injury_flag,
        )
        selections[l_a] = value.evaluate_selection(
            p_away, odds_a, mkt_ml[1], sample_n, odds_age_hours=odds_age_hours,
            steam_pct=sm.get(l_a), league_proven=league_proven, odds_window=odds_window, injury_flag=injury_flag,
        )

    if spread_line is not None:
        mkt_sp = _devig_2way(odds_spread_h, odds_spread_a)
        if mkt_sp:
            ps_h, ps_a = bb_rating.predict_spread(exp_diff, sig_d, spread_line)
            ls_h = f"Handicap (incl. OT): Home ({spread_line:+g})"
            ls_a = f"Handicap (incl. OT): Away ({-spread_line:+g})"
            selections[ls_h] = value.evaluate_selection(
                ps_h, odds_spread_h, mkt_sp[0], sample_n, odds_age_hours=odds_age_hours,
                steam_pct=sm.get(ls_h), league_proven=league_proven, odds_window=odds_window, injury_flag=injury_flag,
            )
            selections[ls_a] = value.evaluate_selection(
                ps_a, odds_spread_a, mkt_sp[1], sample_n, odds_age_hours=odds_age_hours,
                steam_pct=sm.get(ls_a), league_proven=league_proven, odds_window=odds_window, injury_flag=injury_flag,
            )

    if total_line is not None and exp_total is not None:
        mkt_ou = _devig_2way(odds_over, odds_under)
        if mkt_ou:
            p_ov, p_un = bb_rating.predict_total(exp_total, sig_t, total_line)
            lo_v = f"Total (incl. OT): Over {total_line:g}"
            lu_n = f"Total (incl. OT): Under {total_line:g}"
            selections[lo_v] = value.evaluate_selection(
                p_ov, odds_over, mkt_ou[0], sample_n, odds_age_hours=odds_age_hours,
                steam_pct=sm.get(lo_v), league_proven=league_proven, odds_window=odds_window, injury_flag=injury_flag,
            )
            selections[lu_n] = value.evaluate_selection(
                p_un, odds_under, mkt_ou[1], sample_n, odds_age_hours=odds_age_hours,
                steam_pct=sm.get(lu_n), league_proven=league_proven, odds_window=odds_window, injury_flag=injury_flag,
            )

    return {
        "home_team": features.normalize_team(home_team, con, sport_id="sr:sport:2"),
        "away_team": features.normalize_team(away_team, con, sport_id="sr:sport:2"),
        "match_date": match_date,
        "sample_n": sample_n,
        "home_ctx": h_ctx,
        "away_ctx": a_ctx,
        "exp_diff": round(exp_diff, 2),
        "fair_spread_home": round(-exp_diff, 1),
        "exp_total": round(exp_total, 2) if exp_total is not None else None,
        "p_home": round(p_home, 4),
        "p_away": round(p_away, 4),
        "selections": {k: v for k, v in selections.items() if v is not None},
    }


def run_backtest(
    con,
    league_code: str,
    warmup: int = 20,
    min_ev: float = 0.03,
    rating_weight: float = 0.60,
) -> dict:
    """Chronological walk-forward backtest on `historical_bb_matches`."""
    meta = con.execute(
        """SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS max_id,
                  COALESCE(SUM(home_pts + away_pts + COALESCE(odds_h, 0.0) + COALESCE(spread_line, 0.0)), 0.0) AS sig
           FROM historical_bb_matches WHERE league_code = ?""",
        (league_code,),
    ).fetchone()
    n_total, max_id, sig = meta["n"], meta["max_id"], round(float(meta["sig"]), 3)
    if n_total <= warmup:
        return {"n_eval": 0, "reason": f"Need more than {warmup} matches (have {n_total})."}

    cache_key = (league_code, warmup, round(min_ev, 5), round(rating_weight, 5), n_total, max_id, sig)
    if cache_key in _BB_BT_CACHE:
        return _BB_BT_CACHE[cache_key]

    rows = [
        dict(r) for r in con.execute(
            "SELECT * FROM historical_bb_matches WHERE league_code = ? ORDER BY match_date ASC, id ASC",
            (league_code,),
        ).fetchall()
    ]

    tracker = bb_features.ScheduleTracker(maxlen=10)
    el_r: dict[str, float] = {}
    h_games = 0
    h_wins = 0
    prev_season = None

    for wr in rows[:warmup]:
        seas = wr["season"]
        if prev_season is not None and seas != prev_season:
            bb_elo.regress_ratings(el_r, 0.30)
        prev_season = seas
        h_adv = bb_elo.blend_home_adv(h_wins, h_games)
        bb_elo.update_pair(el_r, wr["home_team"], wr["away_team"], wr["home_pts"], wr["away_pts"], home_adv=h_adv)
        tracker.record(wr)
        h_games += 1
        if int(wr["home_pts"]) > int(wr["away_pts"]):
            h_wins += 1

    model_brier, mkt_brier = [], []
    model_ll, mkt_ll = [], []
    cal_buckets = {(0.0, 0.3): [0, 0, 0.0], (0.3, 0.5): [0, 0, 0.0],
                   (0.5, 0.7): [0, 0, 0.0], (0.7, 1.01): [0, 0, 0.0]}

    bets = []
    bet_returns = []
    season_stats: dict[str, list[float]] = {}
    odds_buckets = {"<1.70": [0, 0.0], "1.70-2.30": [0, 0.0], "2.30+": [0, 0.0]}

    ats_correct = ats_total = 0
    ats_model_brier, ats_mkt_brier = [], []
    ats_staked = ats_profit = 0.0
    ats_bets = 0

    ou_correct = ou_total = 0
    ou_model_brier, ou_mkt_brier = [], []
    ou_staked = ou_profit = 0.0
    ou_bets = 0

    b2b_mismatch_games = 0
    b2b_rested_wins = 0

    equity = peak = 1.0
    max_dd = flat_staked = flat_profit = 0.0
    clvs = []

    cached_date = None
    rm = None
    w_eff = max(0.0, min(1.0, rating_weight))
    cur_temp = 1.0
    cal_hist: list[tuple[tuple[float, float], int]] = []
    blend_hist: list[tuple[tuple[float, float] | None, tuple[float, float] | None, int]] = []

    for idx_m, r in enumerate(rows[warmup:]):
        seas = r["season"]
        if prev_season is not None and seas != prev_season:
            bb_elo.regress_ratings(el_r, 0.30)
        prev_season = seas
        mdate = r["match_date"]
        if mdate != cached_date:
            rm = bb_rating.fit_league_model(con, league_code, mdate)
            cached_date = mdate

        if idx_m % 10 == 0 and len(cal_hist) >= 15:
            w_eff = v5_cal.optimal_blend_weight(blend_hist, default=rating_weight)
            cur_temp = v5_cal.fit_temperature(cal_hist)

        h_adv = bb_elo.blend_home_adv(h_wins, h_games)
        h_t, a_t = r["home_team"], r["away_team"]
        h_ctx = tracker.context(h_t, mdate, is_away=False)
        a_ctx = tracker.context(a_t, mdate, is_away=True)
        sample_n = min(h_ctx["played"], a_ctx["played"])

        eff_p = bb_rating.predict_match(rm, h_t, a_t, con=con, home_ctx=h_ctx, away_ctx=a_ctx) if rm else None
        sig_d = eff_p["sigma_diff"] if eff_p else 12.0
        sig_t = eff_p["sigma_total"] if eff_p else 17.5
        elo_p = bb_elo.predict_match(
            el_r, h_t, a_t, con=con, home_adv=h_adv,
            home_fatigue=h_ctx["fatigue_pts"], away_fatigue=a_ctx["fatigue_pts"], sigma_diff=sig_d,
        )

        if eff_p:
            p_raw = w_eff * eff_p["p_home"] + (1.0 - w_eff) * elo_p["p_home"]
            exp_diff = w_eff * eff_p["exp_diff"] + (1.0 - w_eff) * elo_p["exp_diff"]
            exp_total = eff_p["exp_total"]
        else:
            p_raw, exp_diff, exp_total = elo_p["p_home"], elo_p["exp_diff"], None

        p_raw = min(max(p_raw, 0.01), 0.99)
        p_home, p_away = v5_cal.apply_temp_scale((p_raw, 1.0 - p_raw), cur_temp)
        p_home = min(max(p_home, 0.01), 0.99)
        p_away = 1.0 - p_home
        if abs(cur_temp - 1.0) > 1e-6:
            exp_diff = sig_d * basketball_model.norm_ppf(p_home)

        # Strictly post-prediction updates
        bb_elo.update_pair(el_r, h_t, a_t, r["home_pts"], r["away_pts"], home_adv=h_adv)
        tracker.record(r)
        h_games += 1
        if int(r["home_pts"]) > int(r["away_pts"]):
            h_wins += 1

        margin = int(r["home_pts"]) - int(r["away_pts"])
        tot_pts = int(r["home_pts"]) + int(r["away_pts"])
        home_won = 1 if margin > 0 else 0

        # Record strictly past outcomes for next date's calibration (index 0 = Home Win, 1 = Away Win)
        actual_idx = 0 if home_won else 1
        cal_hist.append(((p_raw, 1.0 - p_raw), actual_idx))
        eff_2w = (eff_p["p_home"], eff_p["p_away"]) if eff_p else None
        elo_2w = (elo_p["p_home"], elo_p["p_away"])
        blend_hist.append((eff_2w, elo_2w, actual_idx))

        if h_ctx["is_b2b"] != a_ctx["is_b2b"]:
            b2b_mismatch_games += 1
            rested_won = (not h_ctx["is_b2b"] and margin > 0) or (not a_ctx["is_b2b"] and margin < 0)
            if rested_won:
                b2b_rested_wins += 1

        model_brier.append(_brier_2way(p_home, home_won))
        model_ll.append(_logloss_2way(p_home, home_won))

        for p_i, won_i in ((p_home, home_won), (p_away, 1 - home_won)):
            for (lo, hi), agg in cal_buckets.items():
                if lo <= p_i < hi:
                    agg[0] += 1
                    agg[1] += won_i
                    agg[2] += p_i
                    break

        oh, oa = r["odds_h"], r["odds_a"]
        mkt_ml = _devig_2way(oh, oa)
        if mkt_ml:
            mkt_brier.append(_brier_2way(mkt_ml[0], home_won))
            mkt_ll.append(_logloss_2way(mkt_ml[0], home_won))

            odds_tup = (oh, oa)
            close_tup = (r["close_h"], r["close_a"])
            probs_tup = (p_home, p_away)
            cands = []
            for idx in (0, 1):
                sel_c = value.evaluate_selection(probs_tup[idx], odds_tup[idx], mkt_ml[idx], sample_n=max(sample_n, 10))
                if sel_c and sel_c["is_value"] and sel_c["ev"] >= min_ev:
                    cands.append((idx, sel_c))
            if cands:
                best_i, sel = max(cands, key=lambda x: x[1]["ev"])
                won = best_i == (0 if home_won else 1)
                o = odds_tup[best_i]
                ret = (o - 1.0) if won else -1.0
                flat_staked += 1.0
                flat_profit += ret
                bet_returns.append(ret)

                seas = str(r["season"] or "unknown")
                ss = season_stats.setdefault(seas, [0.0, 0.0])
                ss[0] += 1.0
                ss[1] += ret

                ob_k = "<1.70" if o < 1.70 else ("1.70-2.30" if o <= 2.30 else "2.30+")
                odds_buckets[ob_k][0] += 1
                odds_buckets[ob_k][1] += ret

                stake = equity * sel["kelly_frac"]
                equity += stake * (o - 1.0) if won else -stake
                peak = max(peak, equity)
                dd = (peak - equity) / peak if peak > 0 else 0.0
                max_dd = max(max_dd, dd)

                clv = None
                if close_tup[best_i] and close_tup[best_i] > 1.0:
                    clv = (o / close_tup[best_i]) - 1.0
                    clvs.append(clv)
                bets.append({"date": mdate, "odds": o, "ev": round(sel["ev"], 4), "won": won, "clv": clv})

        # Spread / ATS evaluation
        sp_line = r["spread_line"]
        osh, osa = r["odds_spread_h"], r["odds_spread_a"]
        if sp_line is not None and margin + sp_line != 0:
            home_covered = 1 if (margin + sp_line) > 0 else 0
            ps_h, ps_a = bb_rating.predict_spread(exp_diff, sig_d, sp_line)
            ats_total += 1
            if (ps_h >= 0.5 and home_covered) or (ps_h < 0.5 and not home_covered):
                ats_correct += 1
            ats_model_brier.append((ps_h - home_covered) ** 2)
            mkt_sp = _devig_2way(osh, osa)
            if mkt_sp:
                ats_mkt_brier.append((mkt_sp[0] - home_covered) ** 2)
                for p_s, o_s, m_s, won_s in ((ps_h, osh, mkt_sp[0], home_covered == 1),
                                             (ps_a, osa, mkt_sp[1], home_covered == 0)):
                    s_c = value.evaluate_selection(p_s, o_s, m_s, sample_n=max(sample_n, 10))
                    if s_c and s_c["is_value"] and s_c["ev"] >= min_ev:
                        ats_bets += 1
                        ats_staked += 1.0
                        ats_profit += (o_s - 1.0) if won_s else -1.0
                        break

        # Totals (O/U) evaluation
        tot_line = r["total_line"]
        oov, oun = r["odds_over"], r["odds_under"]
        if exp_total is not None and tot_line is not None and tot_pts != tot_line:
            went_over = 1 if tot_pts > tot_line else 0
            p_ov, p_un = bb_rating.predict_total(exp_total, sig_t, tot_line)
            ou_total += 1
            if (p_ov >= 0.5 and went_over) or (p_ov < 0.5 and not went_over):
                ou_correct += 1
            ou_model_brier.append((p_ov - went_over) ** 2)
            mkt_ou = _devig_2way(oov, oun)
            if mkt_ou:
                ou_mkt_brier.append((mkt_ou[0] - went_over) ** 2)
                for p_o, o_o, m_o, won_o in ((p_ov, oov, mkt_ou[0], went_over == 1),
                                             (p_un, oun, mkt_ou[1], went_over == 0)):
                    o_c = value.evaluate_selection(p_o, o_o, m_o, sample_n=max(sample_n, 10))
                    if o_c and o_c["is_value"] and o_c["ev"] >= min_ev:
                        ou_bets += 1
                        ou_staked += 1.0
                        ou_profit += (o_o - 1.0) if won_o else -1.0
                        break

    n_eval = len(model_brier)
    if n_eval == 0:
        return {"n_eval": 0, "reason": "No evaluable matches."}

    calibration = []
    ece_num = 0.0
    ece_den = 0
    for (lo, hi), (n_b, wins_b, sum_p) in sorted(cal_buckets.items()):
        if n_b > 0:
            pred_avg = sum_p / n_b
            actual_rate = wins_b / n_b
            ece_num += n_b * abs(actual_rate - pred_avg)
            ece_den += n_b
            calibration.append({
                "range": f"{int(lo * 100)}-{min(100, int(hi * 100))}%",
                "n": n_b,
                "pred_avg": round(pred_avg, 4),
                "actual_rate": round(actual_rate, 4),
            })
    ece = round(ece_num / ece_den, 5) if ece_den > 0 else None

    avg_model_brier = round(sum(model_brier) / n_eval, 5)
    avg_model_ll = round(sum(model_ll) / n_eval, 5)
    avg_mkt_brier = round(sum(mkt_brier) / len(mkt_brier), 5) if mkt_brier else None
    avg_mkt_ll = round(sum(mkt_ll) / len(mkt_ll), 5) if mkt_ll else None

    bss = round(1.0 - (avg_model_brier / avg_mkt_brier), 5) if avg_mkt_brier and avg_mkt_brier > 0 else None
    beats_brier = (avg_model_brier < avg_mkt_brier) if avg_mkt_brier is not None else None
    beats_ll = (avg_model_ll < avg_mkt_ll) if avg_mkt_ll is not None else None

    if n_eval < 30:
        verdict = "insufficient_sample"
    elif beats_brier and beats_ll:
        verdict = "beats_market"
    elif beats_brier is None:
        verdict = "no_market_odds"
    else:
        verdict = "underperforms_market"

    flat_roi = round(100.0 * flat_profit / flat_staked, 2) if flat_staked > 0 else None
    roi_ci = None
    t_stat = None
    n_required = None
    if len(bet_returns) >= 5:
        mean_r = sum(bet_returns) / len(bet_returns)
        var_r = sum((x - mean_r) ** 2 for x in bet_returns) / (len(bet_returns) - 1)
        se_pct = 100.0 * math.sqrt(var_r / len(bet_returns))
        roi_ci = (round(100.0 * mean_r - 1.96 * se_pct, 2), round(100.0 * mean_r + 1.96 * se_pct, 2))
        ss = devig.sample_size_check(returns=bet_returns)
        t_stat = ss["t_stat"]
        n_required = ss["n_required"]

    holdout = None
    if n_eval >= 40:
        h_cut = int(n_eval * 0.8)
        h_mb = model_brier[h_cut:]
        h_bets = bets[int(len(bets) * 0.8):] if len(bets) >= 10 else []
        h_rets = bet_returns[int(len(bet_returns) * 0.8):] if len(bet_returns) >= 10 else []
        holdout = {
            "n_eval": len(h_mb),
            "model_brier": round(sum(h_mb) / len(h_mb), 5),
            "n_bets": len(h_bets),
            "flat_roi_pct": round(100.0 * sum(h_rets) / len(h_rets), 2) if h_rets else None,
        }

    by_season = [
        {"season": s, "n_bets": int(v[0]), "roi_pct": round(100.0 * v[1] / v[0], 2)}
        for s, v in sorted(season_stats.items(), reverse=True) if v[0] > 0
    ]
    by_odds_range = [
        {"range": k, "n_bets": int(v[0]), "roi_pct": round(100.0 * v[1] / v[0], 2)}
        for k, v in odds_buckets.items() if v[0] > 0
    ]

    out = {
        "league_code": league_code,
        "n_eval": n_eval,
        "model_brier": avg_model_brier,
        "model_logloss": avg_model_ll,
        "market_brier": avg_mkt_brier,
        "market_logloss": avg_mkt_ll,
        "brier_skill_score": bss,
        "ece": ece,
        "beats_market_brier": beats_brier,
        "beats_market_logloss": beats_ll,
        "verdict": verdict,
        "calibration": calibration,
        "n_bets": len(bets),
        "flat_roi_pct": flat_roi,
        "roi_ci_95": roi_ci,
        "t_stat": t_stat,
        "n_required": n_required,
        "holdout": holdout,
        "kelly_final_equity": round(equity, 4),
        "max_drawdown_pct": round(100.0 * max_dd, 2),
        "avg_clv_pct": round(100.0 * sum(clvs) / len(clvs), 2) if clvs else None,
        "by_season": by_season,
        "by_odds_range": by_odds_range,
        "v5_temp": round(cur_temp, 2),
        "v5_primary_weight": round(w_eff, 2),
        "ats_n_eval": ats_total,
        "ats_accuracy_pct": round(100.0 * ats_correct / ats_total, 1) if ats_total else None,
        "ats_model_brier": round(sum(ats_model_brier) / len(ats_model_brier), 5) if ats_model_brier else None,
        "ats_market_brier": round(sum(ats_mkt_brier) / len(ats_mkt_brier), 5) if ats_mkt_brier else None,
        "ats_n_bets": ats_bets,
        "ats_flat_roi_pct": round(100.0 * ats_profit / ats_staked, 2) if ats_staked > 0 else None,
        "ou_n_eval": ou_total,
        "ou_accuracy_pct": round(100.0 * ou_correct / ou_total, 1) if ou_total else None,
        "ou_model_brier": round(sum(ou_model_brier) / len(ou_model_brier), 5) if ou_model_brier else None,
        "ou_market_brier": round(sum(ou_mkt_brier) / len(ou_mkt_brier), 5) if ou_mkt_brier else None,
        "ou_n_bets": ou_bets,
        "ou_flat_roi_pct": round(100.0 * ou_profit / ou_staked, 2) if ou_staked > 0 else None,
        "b2b_mismatch_games": b2b_mismatch_games,
        "b2b_rested_win_pct": round(100.0 * b2b_rested_wins / b2b_mismatch_games, 1) if b2b_mismatch_games else None,
    }
    if len(_BB_BT_CACHE) >= 32:
        _BB_BT_CACHE.clear()
    _BB_BT_CACHE[cache_key] = out
    return out
