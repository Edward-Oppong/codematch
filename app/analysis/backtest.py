"""Chronological Backtesting & Model Evaluation Framework (CodeMatch 3.0 — Phase 5).

Replays historical matches strictly in date order after a warmup window, refitting
Elo and Dixon-Coles only on prior matches. Compares Brier score, log-loss,
calibration, simulated ROI, max drawdown, and CLV against the bookmaker baseline.
"""
import math

from . import dc_model, devig, elo, v5_cal, value

_BT_CACHE: dict[tuple, dict] = {}


def _brier_1x2(probs: tuple[float, float, float], actual_idx: int) -> float:
    return sum((probs[i] - (1.0 if i == actual_idx else 0.0)) ** 2 for i in range(3))


def _logloss_1x2(probs: tuple[float, float, float], actual_idx: int) -> float:
    return -math.log(max(1e-6, probs[actual_idx]))


def _devig_1x2(oh: float, od: float, oa: float) -> tuple[float, float, float]:
    p = devig.shin((oh, od, oa))
    return p[0], p[1], p[2]


def run_backtest(
    con,
    league_code: str,
    warmup: int = 20,
    min_ev: float = 0.03,
    dc_weight: float = 0.65,
) -> dict:
    """Run a strict chronological walk-forward backtest on `league_code`."""
    meta = con.execute(
        """SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS max_id,
                  COALESCE(SUM(fthg + ftag + COALESCE(odds_h, 0.0) + COALESCE(odds_d, 0.0)), 0.0) AS sig
           FROM historical_matches WHERE league_code = ?""",
        (league_code,),
    ).fetchone()
    n_total, max_id, sig = meta["n"], meta["max_id"], round(float(meta["sig"]), 3)
    if n_total <= warmup:
        return {"n_eval": 0, "reason": f"Need more than {warmup} matches (have {n_total})."}

    cache_key = (league_code, warmup, round(min_ev, 5), round(dc_weight, 5), n_total, max_id, sig)
    if cache_key in _BT_CACHE:
        return _BT_CACHE[cache_key]

    rows = con.execute(
        """SELECT * FROM historical_matches
           WHERE league_code = ?
           ORDER BY match_date ASC, id ASC""",
        (league_code,),
    ).fetchall()

    model_brier = []
    mkt_brier = []
    model_ll = []
    mkt_ll = []
    cal_buckets = {(0.0, 0.3): [0, 0, 0.0], (0.3, 0.5): [0, 0, 0.0],
                   (0.5, 0.7): [0, 0, 0.0], (0.7, 1.01): [0, 0, 0.0]}

    bets = []
    bet_returns = []
    season_stats: dict[str, list[float]] = {}
    odds_buckets = {"<1.80": [0, 0.0], "1.80-2.50": [0, 0.0], "2.50+": [0, 0.0]}

    ou_model_brier = []
    ou_mkt_brier = []
    ou_staked = 0.0
    ou_profit = 0.0
    ou_bets = 0

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    flat_staked = 0.0
    flat_profit = 0.0
    clvs = []

    # Incremental chronological Elo & home-advantage replay (zero future lookahead)
    el_r: dict[str, float] = {}
    h_pts = 0.0
    h_games = 0
    prev_season = None
    for wr in rows[:warmup]:
        seas = wr["season"]
        if prev_season is not None and seas != prev_season:
            elo.regress_ratings(el_r, 0.25)
        prev_season = seas
        h_adv = elo.blend_home_adv(h_pts, h_games)
        h_w, a_w = wr["home_team"], wr["away_team"]
        rh, ra = el_r.get(h_w, elo.BASE_ELO), el_r.get(a_w, elo.BASE_ELO)
        exp_h = elo._expected_score((rh + h_adv) - ra)
        gd_w = wr["fthg"] - wr["ftag"]
        act_h = 1.0 if gd_w > 0 else (0.5 if gd_w == 0 else 0.0)
        delta = elo._k_factor(gd_w) * (act_h - exp_h)
        el_r[h_w] = rh + delta
        el_r[a_w] = ra - delta
        h_pts += act_h
        h_games += 1

    cached_date = None
    dc_m = None
    cal_hist: list[tuple[tuple[float, float, float], int]] = []
    blend_hist: list[tuple[tuple[float, float, float] | None, tuple[float, float, float] | None, int]] = []
    cur_w = dc_weight
    cur_temp = 1.0

    for idx_m, r in enumerate(rows[warmup:]):
        seas = r["season"]
        if prev_season is not None and seas != prev_season:
            elo.regress_ratings(el_r, 0.25)
        prev_season = seas
        mdate = r["match_date"]
        if mdate != cached_date:
            dc_m = dc_model.fit_league_model(con, league_code, mdate)
            cached_date = mdate

        if idx_m % 10 == 0 and len(cal_hist) >= 15:
            cur_w = v5_cal.optimal_blend_weight(blend_hist, default=dc_weight)
            cur_temp = v5_cal.fit_temperature(cal_hist)

        h_adv = elo.blend_home_adv(h_pts, h_games)
        dc_p = dc_model.predict_1x2(dc_m, r["home_team"], r["away_team"], con=con) if dc_m else None
        el_p = elo.predict_1x2(el_r, r["home_team"], r["away_team"], con=con, home_adv=h_adv)
        ens_raw = value.ensemble_1x2(dc_p, el_p, dc_weight=cur_w)
        ens = v5_cal.apply_temp_scale(ens_raw, cur_temp) if ens_raw else None

        # Update Elo and chronological home-advantage counter strictly post-prediction!
        h_m, a_m = r["home_team"], r["away_team"]
        rh_m, ra_m = el_r.get(h_m, elo.BASE_ELO), el_r.get(a_m, elo.BASE_ELO)
        exp_hm = elo._expected_score((rh_m + h_adv) - ra_m)
        gd = r["fthg"] - r["ftag"]
        act_hm = 1.0 if gd > 0 else (0.5 if gd == 0 else 0.0)
        delta_m = elo._k_factor(gd) * (act_hm - exp_hm)
        el_r[h_m] = rh_m + delta_m
        el_r[a_m] = ra_m - delta_m
        h_pts += act_hm
        h_games += 1

        if ens is None:
            continue

        actual_idx = 0 if gd > 0 else (1 if gd == 0 else 2)
        if ens_raw:
            cal_hist.append((ens_raw, actual_idx))
        blend_hist.append((dc_p, el_p, actual_idx))

        model_brier.append(_brier_1x2(ens, actual_idx))
        model_ll.append(_logloss_1x2(ens, actual_idx))

        for i in range(3):
            p_i = ens[i]
            won_i = 1 if i == actual_idx else 0
            for (lo, hi), agg in cal_buckets.items():
                if lo <= p_i < hi:
                    agg[0] += 1
                    agg[1] += won_i
                    agg[2] += p_i
                    break

        oh, od, oa = r["odds_h"], r["odds_d"], r["odds_a"]
        if oh and od and oa and oh > 1.0 and od > 1.0 and oa > 1.0:
            mkt = _devig_1x2(oh, od, oa)
            mkt_brier.append(_brier_1x2(mkt, actual_idx))
            mkt_ll.append(_logloss_1x2(mkt, actual_idx))

            odds_tuple = (oh, od, oa)
            close_tuple = (r["close_h"], r["close_d"], r["close_a"])
            # Evaluate each outcome using shrunk EV + extreme disagreement guard
            candidates = []
            for idx in range(3):
                sel_c = value.evaluate_selection(ens[idx], odds_tuple[idx], mkt[idx], sample_n=10)
                if sel_c and sel_c["is_value"] and sel_c["ev"] >= min_ev:
                    candidates.append((idx, sel_c))
            if candidates:
                best_i, sel = max(candidates, key=lambda x: x[1]["ev"])
                ev = sel["ev"]
                won = best_i == actual_idx
                o = odds_tuple[best_i]
                ret = (o - 1.0) if won else -1.0
                flat_staked += 1.0
                flat_profit += ret
                bet_returns.append(ret)

                seas = str(r["season"] or "unknown")
                ss = season_stats.setdefault(seas, [0.0, 0.0])
                ss[0] += 1.0
                ss[1] += ret

                ob_key = "<1.80" if o < 1.80 else ("1.80-2.50" if o <= 2.50 else "2.50+")
                odds_buckets[ob_key][0] += 1
                odds_buckets[ob_key][1] += ret

                stake = equity * sel["kelly_frac"]
                equity += stake * (o - 1.0) if won else -stake
                peak = max(peak, equity)
                dd = (peak - equity) / peak if peak > 0 else 0.0
                max_dd = max(max_dd, dd)

                clv = None
                if close_tuple[best_i] and close_tuple[best_i] > 1.0:
                    clv = (o / close_tuple[best_i]) - 1.0
                    clvs.append(clv)
                bets.append({"date": mdate, "odds": o, "ev": round(ev, 4), "won": won, "clv": clv})

        # O/U 2.5 evaluation via independent Dixon-Coles
        oo25, ou25 = r["odds_o25"], r["odds_u25"]
        if dc_m and oo25 and ou25 and oo25 > 1.0 and ou25 > 1.0:
            p_o25 = dc_model.predict_label(dc_m, r["home_team"], r["away_team"], "Total: Over 2.5", con=con)
            if p_o25 is not None:
                actual_o = 1.0 if (r["fthg"] + r["ftag"]) > 2 else 0.0
                s_ou = (1.0 / oo25) + (1.0 / ou25)
                mkt_o = (1.0 / oo25) / s_ou
                ou_model_brier.append((p_o25 - actual_o) ** 2)
                ou_mkt_brier.append((mkt_o - actual_o) ** 2)
                for p_side, o_side, m_side, won_side in (
                    (p_o25, oo25, mkt_o, actual_o == 1.0),
                    (1.0 - p_o25, ou25, 1.0 - mkt_o, actual_o == 0.0),
                ):
                    s_ou_sel = value.evaluate_selection(p_side, o_side, m_side, sample_n=10)
                    if s_ou_sel and s_ou_sel["is_value"] and s_ou_sel["ev"] >= min_ev:
                        ou_bets += 1
                        ou_staked += 1.0
                        ou_profit += (o_side - 1.0) if won_side else -1.0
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

    # Holdout slice (Section 09): last 20% of evaluated matches & bets
    holdout = None
    if n_eval >= 40:
        h_cut = int(n_eval * 0.8)
        h_mb = model_brier[h_cut:]
        h_mkb = mkt_brier[h_cut:] if len(mkt_brier) == n_eval else []
        h_bets = bets[int(len(bets) * 0.8):] if len(bets) >= 10 else []
        h_rets = bet_returns[int(len(bet_returns) * 0.8):] if len(bet_returns) >= 10 else []
        h_clvs = [b["clv"] for b in h_bets if b.get("clv") is not None]
        holdout = {
            "n_eval": len(h_mb),
            "model_brier": round(sum(h_mb) / len(h_mb), 5),
            "market_brier": round(sum(h_mkb) / len(h_mkb), 5) if h_mkb else None,
            "n_bets": len(h_bets),
            "flat_roi_pct": round(100.0 * sum(h_rets) / len(h_rets), 2) if h_rets else None,
            "avg_clv_pct": round(100.0 * sum(h_clvs) / len(h_clvs), 2) if h_clvs else None,
        }

    by_season = [
        {"season": s, "n_bets": int(v[0]), "roi_pct": round(100.0 * v[1] / v[0], 2)}
        for s, v in sorted(season_stats.items(), reverse=True) if v[0] > 0
    ]
    by_odds_range = [
        {"range": k, "n_bets": int(v[0]), "roi_pct": round(100.0 * v[1] / v[0], 2)}
        for k, v in odds_buckets.items() if v[0] > 0
    ]

    ou_mb = round(sum(ou_model_brier) / len(ou_model_brier), 5) if ou_model_brier else None
    ou_mkb = round(sum(ou_mkt_brier) / len(ou_mkt_brier), 5) if ou_mkt_brier else None
    ou_bss = round(1.0 - (ou_mb / ou_mkb), 5) if (ou_mb is not None and ou_mkb and ou_mkb > 0) else None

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
        "v5_primary_weight": round(cur_w, 2),
        "ou25_n_eval": len(ou_model_brier),
        "ou25_model_brier": ou_mb,
        "ou25_market_brier": ou_mkb,
        "ou25_brier_skill_score": ou_bss,
        "ou25_n_bets": ou_bets,
        "ou25_flat_roi_pct": round(100.0 * ou_profit / ou_staked, 2) if ou_staked > 0 else None,
    }
    if len(_BT_CACHE) >= 32:
        _BT_CACHE.clear()
    _BT_CACHE[cache_key] = out
    return out
