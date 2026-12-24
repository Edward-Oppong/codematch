"""Independent Dixon-Coles Attack/Defense Goal Model (CodeMatch 3.0 — Phase 2).

Fits team attack and defense strengths directly from `historical_matches` strictly
before `before_date`, with exponential time-decay weighting and shrinkage toward
league-average rates. Uses zero bookmaker odds.
"""
import datetime
import math

from . import poisson
from .features import normalize_team


def fit_league_model(
    con,
    league_code: str,
    before_date: str,
    xi: float = 0.0025,
    reg: float = 1.5,
    iters: int = 25,
    use_sot: bool = True,
) -> dict | None:
    """Fit independent team attack/defense strengths for `league_code` strictly before `before_date`.
    When shots-on-target (`hst`, `ast`) are available, blends 20% SoT-implied goals to reduce noise."""
    rows = con.execute(
        """SELECT match_date, home_team, away_team, fthg, ftag, hst, ast
           FROM historical_matches
           WHERE league_code = ? AND match_date < ?
           ORDER BY match_date ASC""",
        (league_code, before_date),
    ).fetchall()
    if not rows:
        return None

    # Estimate league conversion rate (goals per shot on target) strictly from prior matches
    sot_goals = sum(float(r["fthg"]) + float(r["ftag"]) for r in rows if r["hst"] is not None and r["ast"] is not None)
    sot_total = sum(float(r["hst"]) + float(r["ast"]) for r in rows if r["hst"] is not None and r["ast"] is not None)
    g_per_sot = (sot_goals / sot_total) if (use_sot and sot_total >= 50) else None

    ref = datetime.date.fromisoformat(before_date)
    matches = []
    teams = set()
    team_counts = {}
    w_sum = hg_sum = ag_sum = 0.0
    for r in rows:
        days = max(0, (ref - datetime.date.fromisoformat(r["match_date"])).days)
        w = math.exp(-xi * days)
        h, a = r["home_team"], r["away_team"]
        hg, ag = float(r["fthg"]), float(r["ftag"])
        if g_per_sot is not None and r["hst"] is not None and r["ast"] is not None:
            hg = 0.80 * hg + 0.20 * (float(r["hst"]) * g_per_sot)
            ag = 0.80 * ag + 0.20 * (float(r["ast"]) * g_per_sot)
        matches.append((h, a, hg, ag, w))
        teams.add(h)
        teams.add(a)
        team_counts[h] = team_counts.get(h, 0) + 1
        team_counts[a] = team_counts.get(a, 0) + 1
        w_sum += w
        hg_sum += w * hg
        ag_sum += w * ag

    if w_sum <= 0 or not teams:
        return None

    mu_h = max(0.3, hg_sum / w_sum)
    mu_a = max(0.3, ag_sum / w_sum)

    att = {t: 1.0 for t in teams}
    def_ = {t: 1.0 for t in teams}

    for _ in range(iters):
        att_num = {t: reg for t in teams}
        att_den = {t: reg for t in teams}
        for h, a, hg, ag, w in matches:
            att_num[h] += w * hg
            att_den[h] += w * mu_h * def_[a]
            att_num[a] += w * ag
            att_den[a] += w * mu_a * def_[h]
        for t in teams:
            att[t] = att_num[t] / max(1e-6, att_den[t])
        mean_att = sum(att.values()) / len(att)
        if mean_att > 0:
            for t in teams:
                att[t] /= mean_att

        def_num = {t: reg for t in teams}
        def_den = {t: reg for t in teams}
        for h, a, hg, ag, w in matches:
            def_num[h] += w * ag
            def_den[h] += w * mu_a * att[a]
            def_num[a] += w * hg
            def_den[a] += w * mu_h * att[h]
        for t in teams:
            def_[t] = def_num[t] / max(1e-6, def_den[t])

    # Empirical-Bayes shrinkage toward 1.0 for low-sample teams (prevents 1-2 match extremes)
    for t in teams:
        n_t = team_counts.get(t, 0)
        shrink = n_t / (n_t + 4.0)
        att[t] = min(max(shrink * att[t] + (1.0 - shrink) * 1.0, 0.35), 2.8)
        def_[t] = min(max(shrink * def_[t] + (1.0 - shrink) * 1.0, 0.35), 2.8)

    return {
        "league_code": league_code,
        "before_date": before_date,
        "n_matches": len(matches),
        "mu_h": round(mu_h, 4),
        "mu_a": round(mu_a, 4),
        "att": att,
        "def": def_,
        "team_counts": team_counts,
    }


def _standings_fallback(standing: dict | None, side: str, mu_att: float, mu_def: float) -> tuple[float, float] | None:
    """Estimate shrunk (att, def) multipliers from venue-split league standings when
    historical match data for a team is sparse (<5 matches)."""
    if not standing:
        return None
    played = standing.get("played_home" if side == "home" else "played_away")
    gf = standing.get("gf_home" if side == "home" else "gf_away")
    ga = standing.get("ga_home" if side == "home" else "ga_away")
    if not played or played < 3 or gf is None or ga is None:
        return None
    raw_att = (float(gf) / float(played)) / max(0.3, mu_att)
    raw_def = (float(ga) / float(played)) / max(0.3, mu_def)
    w = float(played) / (float(played) + 6.0)
    att = min(max(w * raw_att + (1.0 - w) * 1.0, 0.50), 2.0)
    def_ = min(max(w * raw_def + (1.0 - w) * 1.0, 0.50), 2.0)
    return att, def_


def predict_lambdas(
    model: dict,
    home_team: str,
    away_team: str,
    con=None,
    home_standing: dict | None = None,
    away_standing: dict | None = None,
) -> tuple[float, float]:
    """Return independent expected goals (lh, la) for a matchup.
    Falls back to venue-split league_standings when a team has <5 historical matches."""
    h = normalize_team(home_team, con)
    a = normalize_team(away_team, con)
    counts = model.get("team_counts") or {}
    att_h = model["att"].get(h, 1.0)
    def_h = model["def"].get(h, 1.0)
    if counts.get(h, 0) < 5:
        fb = _standings_fallback(home_standing, "home", model["mu_h"], model["mu_a"])
        if fb:
            att_h, def_h = fb
    att_a = model["att"].get(a, 1.0)
    def_a = model["def"].get(a, 1.0)
    if counts.get(a, 0) < 5:
        fb = _standings_fallback(away_standing, "away", model["mu_a"], model["mu_h"])
        if fb:
            att_a, def_a = fb
    lh = min(max(model["mu_h"] * att_h * def_a, 0.15), 4.5)
    la = min(max(model["mu_a"] * att_a * def_h, 0.15), 4.5)
    return round(lh, 4), round(la, 4)


def rest_adjusted_lambdas(
    lh: float,
    la: float,
    home_rest: int | None = None,
    away_rest: int | None = None,
) -> tuple[float, float]:
    """Apply a mild fatigue adjustment (-4% scoring rate) when one side has <=3 rest days
    against an opponent with >=6 rest days."""
    if home_rest is not None and away_rest is not None:
        if home_rest <= 3 and away_rest >= 6:
            lh *= 0.96
        elif away_rest <= 3 and home_rest >= 6:
            la *= 0.96
    return round(min(max(lh, 0.15), 4.5), 4), round(min(max(la, 0.15), 4.5), 4)


def predict_fit(
    model: dict,
    home_team: str,
    away_team: str,
    con=None,
    home_rest: int | None = None,
    away_rest: int | None = None,
    home_form5: float | None = None,
    away_form5: float | None = None,
    home_standing: dict | None = None,
    away_standing: dict | None = None,
) -> dict:
    """Return a fit dict compatible with poisson.model_prob().

    home_form5 / away_form5: Sportradar 5-match form index (1.0 = average).
    When provided, we apply a capped blend:
      lambda *= clamp(form5, 0.75, 1.30)^0.25   (25% weight, capped adjustment)
    This keeps the adjustment modest — the historical DC fit is the primary signal.
    """
    lh, la = predict_lambdas(
        model, home_team, away_team, con=con,
        home_standing=home_standing, away_standing=away_standing,
    )
    lh, la = rest_adjusted_lambdas(lh, la, home_rest=home_rest, away_rest=away_rest)

    if home_form5 is not None:
        fi = max(0.75, min(1.30, float(home_form5)))
        lh = lh * (fi ** 0.25)
    if away_form5 is not None:
        fi = max(0.75, min(1.30, float(away_form5)))
        la = la * (fi ** 0.25)

    lh = round(min(max(lh, 0.15), 4.5), 4)
    la = round(min(max(la, 0.15), 4.5), 4)
    return {"lh": lh, "la": la, "total_xg": round(lh + la, 2)}


def predict_1x2(model: dict, home_team: str, away_team: str, con=None) -> tuple[float, float, float]:
    """Return independent Dixon-Coles (p_home, p_draw, p_away) probabilities."""
    lh, la = predict_lambdas(model, home_team, away_team, con=con)
    ph, pd, pa, _ = poisson._match_probs(lh, la)
    return round(ph, 5), round(pd, 5), round(pa, 5)


def predict_label(
    model: dict,
    home_team: str,
    away_team: str,
    label: str,
    con=None,
    home_rest: int | None = None,
    away_rest: int | None = None,
    home_form5: float | None = None,
    away_form5: float | None = None,
    home_standing: dict | None = None,
    away_standing: dict | None = None,
) -> float | None:
    """Price any supported goal/BTTS/1X2/DC/Handicap/Combo label using independent Dixon-Coles."""
    fit = predict_fit(
        model, home_team, away_team, con=con,
        home_rest=home_rest, away_rest=away_rest,
        home_form5=home_form5, away_form5=away_form5,
        home_standing=home_standing, away_standing=away_standing,
    )
    return poisson.model_prob(fit, label)
