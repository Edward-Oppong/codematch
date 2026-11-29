"""Chronological Backtesting & Model Evaluation Framework (CodeMatch 3.0 — Phase 5).

Replays historical matches strictly in date order after a warmup window, refitting
Elo and Dixon-Coles only on prior matches. Compares Brier score, log-loss,
calibration, simulated ROI, max drawdown, and CLV against the bookmaker baseline.
"""
import math

from . import dc_model, elo, value

_BT_CACHE: dict[tuple, dict] = {}


def _brier_1x2(probs: tuple[float, float, float], actual_idx: int) -> float:
    return sum((probs[i] - (1.0 if i == actual_idx else 0.0)) ** 2 for i in range(3))


def _logloss_1x2(probs: tuple[float, float, float], actual_idx: int) -> float:
    return -math.log(max(1e-6, probs[actual_idx]))


def _devig_1x2(oh: float, od: float, oa: float) -> tuple[float, float, float]:
    invs = (1.0 / oh, 1.0 / od, 1.0 / oa)
    s = sum(invs)
    return invs[0] / s, invs[1] / s, invs[2] / s


def run_backtest(
    con,
    league_code: str,
    warmup: int = 20,
    min_ev: float = 0.03,
    dc_weight: float = 0.65,
) -> dict:
    """Run a strict chronological walk-forward backtest on `league_code`."""
    meta = con.execute(
        "SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS max_id FROM historical_matches WHERE league_code = ?",
        (league_code,),
    ).fetchone()
    n_total, max_id = meta["n"], meta["max_id"]
    if n_total <= warmup:
        return {"n_eval": 0, "reason": f"Need more than {warmup} matches (have {n_total})."}

    cache_key = (league_code, warmup, round(min_ev, 5), round(dc_weight, 5), n_total, max_id)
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
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    flat_staked = 0.0
    flat_profit = 0.0
    clvs = []

    # Incremental O(N) Elo replay: warm up on rows[:warmup], then update step-by-step
    el_r: dict[str, float] = {}
    for wr in rows[:warmup]:
        h_w, a_w = wr["home_team"], wr["away_team"]
        rh, ra = el_r.get(h_w, elo.BASE_ELO), el_r.get(a_w, elo.BASE_ELO)
        exp_h = elo._expected_score((rh + elo.HOME_ADV) - ra)
        gd_w = wr["fthg"] - wr["ftag"]
        act_h = 1.0 if gd_w > 0 else (0.5 if gd_w == 0 else 0.0)
        delta = elo._k_factor(gd_w) * (act_h - exp_h)
        el_r[h_w] = rh + delta
        el_r[a_w] = ra - delta

    cached_date = None
    dc_m = None

    for r in rows[warmup:]:
        mdate = r["match_date"]
        if mdate != cached_date:
            dc_m = dc_model.fit_league_model(con, league_code, mdate)
            cached_date = mdate

        dc_p = dc_model.predict_1x2(dc_m, r["home_team"], r["away_team"], con=con) if dc_m else None
        el_p = elo.predict_1x2(el_r, r["home_team"], r["away_team"], con=con)
        ens = value.ensemble_1x2(dc_p, el_p, dc_weight=dc_weight)

        # Update Elo incrementally after predicting this match (strictly post-prediction!)
        h_m, a_m = r["home_team"], r["away_team"]
        rh_m, ra_m = el_r.get(h_m, elo.BASE_ELO), el_r.get(a_m, elo.BASE_ELO)
        exp_hm = elo._expected_score((rh_m + elo.HOME_ADV) - ra_m)
        gd = r["fthg"] - r["ftag"]
        act_hm = 1.0 if gd > 0 else (0.5 if gd == 0 else 0.0)
        delta_m = elo._k_factor(gd) * (act_hm - exp_hm)
        el_r[h_m] = rh_m + delta_m
        el_r[a_m] = ra_m - delta_m

        if ens is None:
            continue

        actual_idx = 0 if gd > 0 else (1 if gd == 0 else 2)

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
            # Pick at most the highest-EV outcome on this match if >= min_ev
            best_i = max(range(3), key=lambda idx: ens[idx] * odds_tuple[idx] - 1.0)
            ev = ens[best_i] * odds_tuple[best_i] - 1.0
            if ev >= min_ev:
                sel = value.evaluate_selection(ens[best_i], odds_tuple[best_i], mkt[best_i], sample_n=10)
                won = best_i == actual_idx
                o = odds_tuple[best_i]
                flat_staked += 1.0
                flat_profit += (o - 1.0) if won else -1.0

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

    n_eval = len(model_brier)
    if n_eval == 0:
        return {"n_eval": 0, "reason": "No evaluable matches."}

    calibration = []
    for (lo, hi), (n_b, wins_b, sum_p) in sorted(cal_buckets.items()):
        if n_b > 0:
            calibration.append({
                "range": f"{int(lo * 100)}-{min(100, int(hi * 100))}%",
                "n": n_b,
                "pred_avg": round(sum_p / n_b, 4),
                "actual_rate": round(wins_b / n_b, 4),
            })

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

    out = {
        "league_code": league_code,
        "n_eval": n_eval,
        "model_brier": avg_model_brier,
        "model_logloss": avg_model_ll,
        "market_brier": avg_mkt_brier,
        "market_logloss": avg_mkt_ll,
        "brier_skill_score": bss,
        "beats_market_brier": beats_brier,
        "beats_market_logloss": beats_ll,
        "verdict": verdict,
        "calibration": calibration,
        "n_bets": len(bets),
        "flat_roi_pct": round(100.0 * flat_profit / flat_staked, 2) if flat_staked > 0 else None,
        "kelly_final_equity": round(equity, 4),
        "max_drawdown_pct": round(100.0 * max_dd, 2),
        "avg_clv_pct": round(100.0 * sum(clvs) / len(clvs), 2) if clvs else None,
    }
    if len(_BT_CACHE) >= 32:
        _BT_CACHE.clear()
    _BT_CACHE[cache_key] = out
    return out
