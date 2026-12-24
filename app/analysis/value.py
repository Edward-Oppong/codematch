"""Ensemble Prediction & Value Detection Engine (CodeMatch 3.0 — Phase 2/3).

Computes independent outcome probabilities (combining Dixon-Coles and Elo),
compares them against bookmaker odds via EV = p * O - 1, and applies
sample-size uncertainty and Quarter-Kelly stake sizing.
"""
import math

from . import dc_model, devig, elo, features


def ensemble_1x2(
    dc_probs: tuple[float, float, float] | None,
    elo_probs: tuple[float, float, float] | None,
    dc_weight: float = 0.65,
) -> tuple[float, float, float] | None:
    """Blend independent Dixon-Coles and Elo 1X2 probabilities."""
    if dc_probs and elo_probs:
        w_dc = max(0.0, min(1.0, dc_weight))
        w_el = 1.0 - w_dc
        ph = w_dc * dc_probs[0] + w_el * elo_probs[0]
        pd = w_dc * dc_probs[1] + w_el * elo_probs[1]
        pa = w_dc * dc_probs[2] + w_el * elo_probs[2]
        s = ph + pd + pa
        return round(ph / s, 5), round(pd / s, 5), round(pa / s, 5)
    return dc_probs or elo_probs


def evaluate_selection(
    model_prob: float | None,
    odds: float | None,
    market_prob: float | None = None,
    sample_n: int = 0,
    kelly_fraction: float = 0.25,
    max_kelly: float = 0.05,
    max_edge_guard: float = 0.18,
    market_prior: float = 0.10,
    odds_age_hours: float | None = None,
    max_age_hours: float = 24.0,
    market_supported: bool = True,
    steam_pct: float | None = None,
    max_drift_pct: float = 4.0,
    league_proven: bool = True,
    odds_window: tuple[float, float] = (1.15, 6.0),
    injury_flag: bool = False,
) -> dict | None:
    """Evaluate a single selection for Expected Value (EV = p*O - 1), probability edge,
    uncertainty-adjusted EV, odds freshness, anti-steam veto, injury hold, backtest-proven
    league gate, and Quarter-Kelly stake fraction.
    """
    if model_prob is None or odds is None or odds <= 1.0 or not (0.0 < model_prob < 1.0):
        return None
    mkt_p = market_prob if (market_prob is not None and 0.0 < market_prob < 1.0) else (1.0 / odds)

    # Mild shrinkage toward market prior (stronger when sample_n < 10)
    prior_w = max(market_prior, 0.25) if sample_n < 10 else market_prior
    eff_prob = (1.0 - prior_w) * model_prob + prior_w * mkt_p if market_prob is not None else model_prob

    fair_odds = 1.0 / eff_prob
    ev = eff_prob * odds - 1.0
    edge = eff_prob - mkt_p
    extreme_disagreement = edge > max_edge_guard
    is_stale = bool(odds_age_hours is not None and odds_age_hours > max_age_hours)
    anti_steam = bool(steam_pct is not None and steam_pct >= max_drift_pct)
    unproven_league = not bool(league_proven)
    tail_odds = bool(float(odds) < odds_window[0] or float(odds) > odds_window[1])
    inj_hold = bool(injury_flag)

    # Uncertainty-discounted EV: penalizes small sample sizes so high-sample edges rank higher
    certainty_w = math.sqrt(max(0, sample_n) / (max(0, sample_n) + 10.0))
    adj_ev = ev * certainty_w * (0.0 if (is_stale or anti_steam or inj_hold) else 1.0)

    b = odds - 1.0
    raw_kelly = (b * eff_prob - (1.0 - eff_prob)) / b
    # Model estimation error band shrinks with sample size (Section 03 / 09)
    est_error = max(0.012, 0.08 / math.sqrt(max(0, sample_n) + 4.0))
    prob_gap = eff_prob - (1.0 / float(odds))
    clears_error = prob_gap > est_error
    req_sample = devig.sample_size_check(edge=ev, prob=eff_prob, odds=float(odds))["n_required"] if ev > 0 else None

    blocked = (
        extreme_disagreement or is_stale or anti_steam or unproven_league
        or tail_odds or inj_hold or not market_supported or sample_n < 5
    )
    if blocked or raw_kelly <= 0:
        stake_frac = 0.0
    else:
        # Shrink Kelly when edge barely exceeds estimation error (Section 03 / 11)
        conf_scale = 1.0 if clears_error else 0.35
        stake_frac = max(0.0, min(max_kelly, kelly_fraction * raw_kelly * conf_scale))

    if sample_n >= 10:
        confidence = "high"
    elif sample_n >= 5:
        confidence = "medium"
    else:
        confidence = "low"

    return {
        "model_prob": round(model_prob, 5),
        "eff_prob": round(eff_prob, 5),
        "market_prob": round(mkt_p, 5),
        "odds": round(float(odds), 3),
        "fair_odds": round(fair_odds, 3),
        "ev": round(ev, 5),
        "adj_ev": round(adj_ev, 5),
        "edge": round(edge, 5),
        "prob_gap": round(prob_gap, 5),
        "est_error": round(est_error, 5),
        "clears_error": clears_error,
        "n_required": req_sample,
        "kelly_frac": round(stake_frac, 5),
        "confidence": confidence,
        "extreme_disagreement": extreme_disagreement,
        "is_stale": is_stale,
        "anti_steam": anti_steam,
        "steam_pct": round(float(steam_pct), 2) if steam_pct is not None else None,
        "league_proven": bool(league_proven),
        "unproven_league": unproven_league,
        "tail_odds": tail_odds,
        "injury_hold": inj_hold,
        "market_supported": market_supported,
        "is_value": (
            ev > 0.0
            and edge > 0.0
            and not blocked
        ),
    }


def evaluate_match_1x2(
    con,
    league_code: str,
    home_team: str,
    away_team: str,
    match_date: str,
    odds_h: float,
    odds_d: float,
    odds_a: float,
    dc_model_obj: dict | None = None,
    elo_ratings: dict[str, float] | None = None,
    odds_age_hours: float | None = None,
    home_form5: float | None = None,
    away_form5: float | None = None,
    home_standing: dict | None = None,
    away_standing: dict | None = None,
    steam_by_side: dict[str, float | None] | None = None,
    league_proven: bool = True,
    odds_window: tuple[float, float] = (1.15, 6.0),
    dc_weight: float = 0.65,
    temp: float = 1.0,
) -> dict | None:
    """Independently predict 1X2 for a match before `match_date` and evaluate all 3 outcomes for value."""
    from . import v5_cal
    dc_m = dc_model_obj if dc_model_obj is not None else dc_model.fit_league_model(con, league_code, match_date)
    el_r = elo_ratings if elo_ratings is not None else elo.compute_ratings(con, league_code, match_date)

    h_form = features.team_form(con, home_team, match_date, n=10)
    a_form = features.team_form(con, away_team, match_date, n=10)
    sample_n = min(h_form["played"], a_form["played"])

    if dc_m:
        from . import poisson
        fit = dc_model.predict_fit(
            dc_m, home_team, away_team, con=con,
            home_rest=h_form.get("rest_days"), away_rest=a_form.get("rest_days"),
            home_form5=home_form5, away_form5=away_form5,
            home_standing=home_standing, away_standing=away_standing,
        )
        ph, pd, pa, _ = poisson._match_probs(fit["lh"], fit["la"])
        dc_p = (round(ph, 5), round(pd, 5), round(pa, 5))
    else:
        dc_p = None
    el_p = elo.predict_1x2(el_r, home_team, away_team, con=con) if el_r else None
    ens = ensemble_1x2(dc_p, el_p, dc_weight=dc_weight)
    if ens is None:
        return None
    if abs(temp - 1.0) > 1e-6:
        ens = v5_cal.apply_temp_scale(ens, temp)

    mkt_probs = devig.shin((odds_h, odds_d, odds_a))
    sb = steam_by_side or {}

    return {
        "home_team": features.normalize_team(home_team, con, sport_id="sr:sport:1"),
        "away_team": features.normalize_team(away_team, con, sport_id="sr:sport:1"),
        "match_date": match_date,
        "sample_n": sample_n,
        "home_rest": h_form.get("rest_days"),
        "away_rest": a_form.get("rest_days"),
        "dc_probs": dc_p,
        "elo_probs": el_p,
        "ensemble_probs": ens,
        "Home": evaluate_selection(ens[0], odds_h, mkt_probs[0], sample_n, odds_age_hours=odds_age_hours,
                                   steam_pct=sb.get("Home"), league_proven=league_proven, odds_window=odds_window),
        "Draw": evaluate_selection(ens[1], odds_d, mkt_probs[1], sample_n, odds_age_hours=odds_age_hours,
                                   steam_pct=sb.get("Draw"), league_proven=league_proven, odds_window=odds_window),
        "Away": evaluate_selection(ens[2], odds_a, mkt_probs[2], sample_n, odds_age_hours=odds_age_hours,
                                   steam_pct=sb.get("Away"), league_proven=league_proven, odds_window=odds_window),
    }
