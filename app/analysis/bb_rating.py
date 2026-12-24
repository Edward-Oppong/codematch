"""Independent Pace-Adjusted Offensive / Defensive Rating Model for Basketball.

Fits team offensive efficiency, defensive efficiency, and pace strictly from
`historical_bb_matches` before `before_date`, using exponential time decay and
Empirical-Bayes shrinkage. Incorporates B2B/3-in-4 schedule fatigue and Sportradar
form/standings adjustments.
"""
from __future__ import annotations

import datetime
import math

from . import basketball_model, bb_features
from .features import normalize_team


def fit_league_model(
    con,
    league_code: str,
    before_date: str,
    xi: float = 0.0045,
    reg: float = 4.0,
    iters: int = 20,
) -> dict | None:
    rows = con.execute(
        """SELECT match_date, home_team, away_team, home_pts, away_pts,
                  went_ot, home_q1, away_q1, home_q2, away_q2,
                  home_q3, away_q3, home_q4, away_q4,
                  home_fga, home_fta, home_orb, home_tov,
                  away_fga, away_fta, away_orb, away_tov
           FROM historical_bb_matches
           WHERE league_code = ? AND match_date < ?
           ORDER BY match_date ASC""",
        (league_code, before_date),
    ).fetchall()
    if not rows:
        return None

    ref = datetime.date.fromisoformat(before_date)
    matches = []
    teams = set()
    w_sum = h_sum = a_sum = pace_w_sum = pace_sum = 0.0
    ot_fallback_scale = (48.0 / 53.0) if league_code in ("NBA",) else (40.0 / 45.0)

    for r in rows:
        days = max(0, (ref - datetime.date.fromisoformat(r["match_date"])).days)
        w = math.exp(-xi * days)
        h, a = r["home_team"], r["away_team"]
        hp_raw, ap_raw = float(r["home_pts"]), float(r["away_pts"])

        h_poss = bb_features.estimate_possessions(r["home_fga"], r["home_fta"], r["home_orb"], r["home_tov"])
        a_poss = bb_features.estimate_possessions(r["away_fga"], r["away_fta"], r["away_orb"], r["away_tov"])
        poss = 0.5 * (h_poss + a_poss) if (h_poss and a_poss) else None

        # Strip overtime inflation from scoring & pace so OT games don't bias future Over/Under totals
        hp, ap = hp_raw, ap_raw
        if r["went_ot"]:
            q_h = (r["home_q1"], r["home_q2"], r["home_q3"], r["home_q4"])
            q_a = (r["away_q1"], r["away_q2"], r["away_q3"], r["away_q4"])
            if all(x is not None for x in q_h) and all(x is not None for x in q_a):
                hp = float(sum(q_h))
                ap = float(sum(q_a))
                if poss and (hp_raw + ap_raw) > 0:
                    poss = poss * ((hp + ap) / (hp_raw + ap_raw))
            else:
                hp = hp_raw * ot_fallback_scale
                ap = ap_raw * ot_fallback_scale
                if poss:
                    poss = poss * ot_fallback_scale

        if poss:
            pace_w_sum += w
            pace_sum += w * poss

        matches.append((h, a, hp, ap, w, poss))
        teams.add(h)
        teams.add(a)
        w_sum += w
        h_sum += w * hp
        a_sum += w * ap

    if w_sum <= 0 or len(matches) < 5:
        return None

    avg_h = h_sum / w_sum
    avg_a = a_sum / w_sum
    base_pts = 0.5 * (avg_h + avg_a)
    home_court_pts = min(max(avg_h - avg_a, 0.5), 6.5)
    use_poss = pace_w_sum >= 0.4 * w_sum
    league_pace = (pace_sum / pace_w_sum) if (use_poss and pace_w_sum > 0) else 96.0
    base_rtg = (100.0 * base_pts / league_pace) if use_poss else base_pts

    # Additive model in efficiency space (points per 100 possessions if boxscore available, else points per game):
    #   expected_home_eff = base_rtg + home_adv/2 + off[h] + def[a]
    #   expected_away_eff = base_rtg - home_adv/2 + off[a] + def[h]
    #   (positive def means team allows MORE points than average)
    off = {t: 0.0 for t in teams}
    defn = {t: 0.0 for t in teams}
    pace_delta = {t: 0.0 for t in teams}
    hc_eff = (100.0 * home_court_pts / league_pace) if use_poss else home_court_pts

    for _ in range(iters):
        off_num = {t: 0.0 for t in teams}
        off_den = {t: reg for t in teams}
        def_num = {t: 0.0 for t in teams}
        def_den = {t: reg for t in teams}
        for h, a, hp, ap, w, poss in matches:
            h_eff = (100.0 * hp / poss) if (use_poss and poss) else hp
            a_eff = (100.0 * ap / poss) if (use_poss and poss) else ap

            off_num[h] += w * (h_eff - (base_rtg + 0.5 * hc_eff + defn[a]))
            off_den[h] += w
            off_num[a] += w * (a_eff - (base_rtg - 0.5 * hc_eff + defn[h]))
            off_den[a] += w

            def_num[a] += w * (h_eff - (base_rtg + 0.5 * hc_eff + off[h]))
            def_den[a] += w
            def_num[h] += w * (a_eff - (base_rtg - 0.5 * hc_eff + off[a]))
            def_den[h] += w

        off = {t: off_num[t] / off_den[t] for t in teams}
        defn = {t: def_num[t] / def_den[t] for t in teams}
        # Zero-center
        mo = sum(off.values()) / len(teams)
        md = sum(defn.values()) / len(teams)
        off = {t: v - mo for t, v in off.items()}
        defn = {t: v - md for t, v in defn.items()}

    if use_poss:
        for _ in range(8):
            p_num = {t: 0.0 for t in teams}
            p_den = {t: reg for t in teams}
            for h, a, _hp, _ap, w, poss in matches:
                if not poss:
                    continue
                p_num[h] += w * (poss - (league_pace + pace_delta[a]))
                p_den[h] += w
                p_num[a] += w * (poss - (league_pace + pace_delta[h]))
                p_den[a] += w
            pace_delta = {t: p_num[t] / p_den[t] for t in teams}
            mp = sum(pace_delta.values()) / len(teams)
            pace_delta = {t: v - mp for t, v in pace_delta.items()}

    # Empirical residual standard deviations for margin and total
    diff_sq = tot_sq = rw_sum = 0.0
    for h, a, hp, ap, w, _poss in matches:
        p_mult = ((league_pace + pace_delta[h] + pace_delta[a]) / 100.0) if use_poss else 1.0
        eh = (base_rtg + 0.5 * hc_eff + off[h] + defn[a]) * p_mult
        ea = (base_rtg - 0.5 * hc_eff + off[a] + defn[h]) * p_mult
        diff_sq += w * ((hp - ap) - (eh - ea)) ** 2
        tot_sq += w * ((hp + ap) - (eh + ea)) ** 2
        rw_sum += w

    sigma_diff = min(max(math.sqrt(diff_sq / max(rw_sum, 1.0)), 9.0), 16.0)
    sigma_total = min(max(math.sqrt(tot_sq / max(rw_sum, 1.0)), 13.0), 23.0)

    return {
        "league_code": league_code,
        "n_matches": len(matches),
        "use_poss": use_poss,
        "league_pace": round(league_pace, 3),
        "base_rtg": round(base_rtg, 3),
        "hc_eff": round(hc_eff, 3),
        "home_court_pts": round(home_court_pts, 3),
        "off": off,
        "def": defn,
        "pace_delta": pace_delta,
        "sigma_diff": round(sigma_diff, 3),
        "sigma_total": round(sigma_total, 3),
    }


def predict_match(
    model: dict | None,
    home_team: str,
    away_team: str,
    con=None,
    home_ctx: dict | None = None,
    away_ctx: dict | None = None,
    home_form5: float | None = None,
    away_form5: float | None = None,
    home_standing: dict | None = None,
    away_standing: dict | None = None,
) -> dict | None:
    if not model:
        return None
    h = normalize_team(home_team, con, sport_id="sr:sport:2") if con is not None else home_team
    a = normalize_team(away_team, con, sport_id="sr:sport:2") if con is not None else away_team

    p_mult = (
        (model["league_pace"] + model["pace_delta"].get(h, 0.0) + model["pace_delta"].get(a, 0.0)) / 100.0
        if model["use_poss"] else 1.0
    )
    eh = (model["base_rtg"] + 0.5 * model["hc_eff"] + model["off"].get(h, 0.0) + model["def"].get(a, 0.0)) * p_mult
    ea = (model["base_rtg"] - 0.5 * model["hc_eff"] + model["off"].get(a, 0.0) + model["def"].get(h, 0.0)) * p_mult

    # Basketball schedule fatigue (B2B, 3-in-4, road trip)
    h_fat = (home_ctx or {}).get("fatigue_pts") or 0.0
    a_fat = (away_ctx or {}).get("fatigue_pts") or 0.0
    eh += h_fat * 0.75
    ea += a_fat * 0.75

    # Optional Sportradar form_5 & standing adjustments (bounded)
    if home_form5 is not None and away_form5 is not None:
        fh = max(0.75, min(1.30, float(home_form5)))
        fa = max(0.75, min(1.30, float(away_form5)))
        delta_f = max(-2.5, min(2.5, (fh - fa) * 5.0))
        eh += 0.5 * delta_f
        ea -= 0.5 * delta_f
    if home_standing and away_standing:
        ph, pa = home_standing.get("pos_home"), away_standing.get("pos_away")
        if ph and pa:
            st_d = max(-1.5, min(1.5, (pa - ph) * 0.12))
            eh += 0.5 * st_d
            ea -= 0.5 * st_d

    exp_diff = eh - ea
    exp_total = eh + ea
    sig_d = model["sigma_diff"]
    sig_t = model["sigma_total"]
    p_home = min(max(basketball_model.norm_cdf(exp_diff / sig_d), 0.01), 0.99)

    return {
        "exp_home_pts": round(eh, 2),
        "exp_away_pts": round(ea, 2),
        "exp_diff": round(exp_diff, 2),
        "exp_total": round(exp_total, 2),
        "fair_spread_home": round(-exp_diff, 1),
        "sigma_diff": sig_d,
        "sigma_total": sig_t,
        "p_home": round(p_home, 5),
        "p_away": round(1.0 - p_home, 5),
    }


def predict_spread(exp_diff: float, sigma_diff: float, home_line: float) -> tuple[float, float]:
    """Return (p_home_cover, p_away_cover) excluding exact tie on whole lines."""
    is_whole = abs(home_line - round(home_line)) < 1e-6
    if is_whole:
        p_h = 1.0 - basketball_model.norm_cdf((-home_line + 0.5 - exp_diff) / sigma_diff)
        p_a = basketball_model.norm_cdf((-home_line - 0.5 - exp_diff) / sigma_diff)
        denom = p_h + p_a
        return (p_h / denom, p_a / denom) if denom > 0 else (0.5, 0.5)
    p_h = 1.0 - basketball_model.norm_cdf((-home_line - exp_diff) / sigma_diff)
    return min(max(p_h, 0.01), 0.99), min(max(1.0 - p_h, 0.01), 0.99)


def predict_total(exp_total: float, sigma_total: float, total_line: float) -> tuple[float, float]:
    """Return (p_over, p_under) excluding exact tie on whole lines."""
    is_whole = abs(total_line - round(total_line)) < 1e-6
    if is_whole:
        p_ov = 1.0 - basketball_model.norm_cdf((total_line + 0.5 - exp_total) / sigma_total)
        p_un = basketball_model.norm_cdf((total_line - 0.5 - exp_total) / sigma_total)
        denom = p_ov + p_un
        return (p_ov / denom, p_un / denom) if denom > 0 else (0.5, 0.5)
    p_ov = 1.0 - basketball_model.norm_cdf((total_line - exp_total) / sigma_total)
    return min(max(p_ov, 0.01), 0.99), min(max(1.0 - p_ov, 0.01), 0.99)
