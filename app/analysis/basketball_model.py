"""Implied Gaussian Match Model for Basketball.

SportyBet's main Basketball lines — Winner (incl. OT), Handicap (incl. OT), and Total (incl. OT) —
uniquely imply normal distributions for:
  - Margin of victory  M = H - A ~ N(mu_diff, sigma_diff^2)
  - Total points       T = H + A ~ N(mu_total, sigma_total^2)
  - Team points        H ~ N((mu_total + mu_diff)/2, sigma_team^2),
                       A ~ N((mu_total - mu_diff)/2, sigma_team^2)

These fitted distributions price alternative spreads, totals, team totals, halves, and quarters
without needing external boxscore data, stripping bookmaker margin padding and flagging traps.
"""
from __future__ import annotations

import math
import re

from . import devig

DEFAULT_SIGMA_DIFF = 12.0
DEFAULT_SIGMA_TOTAL = 17.5

_SQRT2 = math.sqrt(2.0)
_HCP_RE = re.compile(r"^(Home|Away)\s*\(?([+-]?\d+(?:\.\d+)?)\)?$")
_OU_RE = re.compile(r"^(Over|Under)\s+(\d+(?:\.\d+)?)$")


def norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / _SQRT2))


def norm_ppf(p: float) -> float:
    """Acklam's rational approximation to the inverse standard normal CDF."""
    p = min(max(p, 1e-9), 1.0 - 1e-9)
    a = (-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00)
    b = (-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00)
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / (
            ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
        )
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / (
            ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
        )
    q = p - 0.5
    r = q * q
    return (((((a[0]*r + a[1])*r + a[2])*r + a[3])*r + a[4])*r + a[5]) * q / (
        (((((b[0]*r + b[1])*r + b[2])*r + b[3])*r + b[4])*r + 1.0)
    )


def _devig_two_way(o_a: float | None, o_b: float | None, p_a: float | None, p_b: float | None) -> float | None:
    if o_a and o_a > 1.0 and o_b and o_b > 1.0:
        return devig.normalize((o_a, o_b), method="smart")[0]
    if p_a is not None and p_b is not None and (p_a + p_b) > 0:
        return p_a / (p_a + p_b)
    if p_a is not None and 0 < p_a < 1:
        return p_a
    if p_b is not None and 0 < p_b < 1:
        return 1.0 - p_b
    return None


def _is_whole(x: float) -> bool:
    return abs(x - round(x)) < 1e-6


def _extract_anchors(picks_list: list[dict]):
    """Extract de-vigged (threshold, p_home_or_over) points for margin and total."""
    ml_h = ml_a = None
    spread_pairs: dict[float, dict[str, tuple[float | None, float | None]]] = {}
    total_pairs: dict[float, dict[str, tuple[float | None, float | None]]] = {}

    for p in picks_list:
        lbl = (p.get("label") or "").strip()
        prob, odds = p.get("prob"), p.get("odds")
        if (prob is None or prob <= 0) and (odds is None or odds <= 1.0):
            continue
        prefix, _, rest = lbl.partition(": ")
        plow = prefix.lower()

        if plow in ("winner (incl. ot)", "winner"):
            r = rest.strip().lower()
            if r in ("home", "1"):
                ml_h = (odds, prob)
            elif r in ("away", "2"):
                ml_a = (odds, prob)

        elif plow in ("handicap (incl. ot)", "asian handicap", "handicap"):
            if "1h" in plow or "2h" in plow or "1q" in plow or "2q" in plow or "3q" in plow or "4q" in plow:
                continue
            m = _HCP_RE.match(rest.strip())
            if m:
                side, line = m.group(1), float(m.group(2))
                # Canonical key is home handicap line: Home (-5.5) pairs with Away (+5.5)
                home_line = line if side == "Home" else -line
                spread_pairs.setdefault(home_line, {})[side] = (odds, prob)

        elif plow in ("total (incl. ot)", "total"):
            if "1h" in plow or "2h" in plow or "1q" in plow or "2q" in plow or "3q" in plow or "4q" in plow or "home" in plow or "away" in plow:
                continue
            m = _OU_RE.match(rest.strip())
            if m:
                kind, line = m.group(1), float(m.group(2))
                total_pairs.setdefault(line, {})[kind] = (odds, prob)

    margin_pts = []
    if ml_h or ml_a:
        oh, ph = ml_h or (None, None)
        oa, pa = ml_a or (None, None)
        p_win = _devig_two_way(oh, oa, ph, pa)
        if p_win is not None:
            margin_pts.append((0.0, min(max(p_win, 0.02), 0.98), 1.5))

    for hline, sides in spread_pairs.items():
        if _is_whole(hline):
            continue  # skip pushable integer spreads for clean CDF anchor fitting
        oh, ph = sides.get("Home", (None, None))
        oa, pa = sides.get("Away", (None, None))
        p_cov = _devig_two_way(oh, oa, ph, pa)
        if p_cov is not None:
            # Home (+hline) covers when (H - A) > -hline
            thresh = -hline
            weight = 2.0 if abs(p_cov - 0.5) < 0.15 else 1.0
            margin_pts.append((thresh, min(max(p_cov, 0.02), 0.98), weight))

    total_pts = []
    for line, sides in total_pairs.items():
        if _is_whole(line):
            continue
        oo, po = sides.get("Over", (None, None))
        ou, pu = sides.get("Under", (None, None))
        p_over = _devig_two_way(oo, ou, po, pu)
        if p_over is not None:
            weight = 2.0 if abs(p_over - 0.5) < 0.15 else 1.0
            total_pts.append((line, min(max(p_over, 0.02), 0.98), weight))

    return margin_pts, total_pts


def _fit_1d(pts: list[tuple[float, float, float]], default_sigma: float, sigma_bounds: tuple[float, float]):
    """Fit (mu, sigma) to points (threshold, P(X > threshold), weight)."""
    if not pts:
        return None, default_sigma
    if len(pts) == 1:
        thresh, p, _ = pts[0]
        return thresh + default_sigma * norm_ppf(p), default_sigma

    # Weighted least-squares across sigma grid, then golden-like local refinement
    s_lo, s_hi = sigma_bounds
    best_mu = pts[0][0]
    best_sig = default_sigma
    best_loss = 1e18

    def eval_sig(sig: float):
        w_sum = sum(w for _, _, w in pts)
        mu_est = sum(w * (t + sig * norm_ppf(p)) for t, p, w in pts) / w_sum
        err = sum(w * (norm_cdf((mu_est - t) / sig) - p) ** 2 for t, p, w in pts)
        # Mild shrinkage towards default_sigma so noisy alt lines don't collapse/explode sigma
        err += 1e-4 * ((sig - default_sigma) / default_sigma) ** 2
        return err, mu_est

    for step in range(45):
        sig = s_lo + (s_hi - s_lo) * (step / 44.0)
        err, mu_est = eval_sig(sig)
        if err < best_loss:
            best_loss, best_mu, best_sig = err, mu_est, sig

    return best_mu, best_sig


_PERIODS = {"1h": 0.7071, "2h": 0.7071, "1q": 0.5, "2q": 0.5, "3q": 0.5, "4q": 0.5}


def _period_shares(picks_list: list[dict], mu_total: float, sig_total: float) -> dict[str, float]:
    """The share of the points each half and quarter brings, read from its own over/under lines. A fixed share does not
    fit every game: on a real NBA game the first half lines sat at 52% of the total, not at 49.5%."""
    pairs: dict[str, dict[float, dict]] = {}
    for p in picks_list:
        prefix, _, rest = (p.get("label") or "").partition(": ")
        per, m = prefix.lower()[:2], _OU_RE.match(rest.strip())
        if per in _PERIODS and prefix.lower() == f"{per} total" and m and not _is_whole(float(m.group(2))):
            pairs.setdefault(per, {}).setdefault(float(m.group(2)), {})[m.group(1)] = (p.get("odds"), p.get("prob"))
    out = {}
    for per, lines in pairs.items():
        sig, mus = sig_total * _PERIODS[per], []
        for line, s in lines.items():
            (oo, po), (ou, pu) = s.get("Over", (None, None)), s.get("Under", (None, None))
            q = _devig_two_way(oo, ou, po, pu)
            if q is not None and 0.2 <= q <= 0.8:
                mus.append(line + sig * norm_ppf(q))
        if mus and 0.15 < sum(mus) / len(mus) / mu_total < 0.65:
            out[per] = sum(mus) / len(mus) / mu_total
    return out


def fit_event(picks_list: list[dict]) -> dict | None:
    """Fit implied Gaussian margin & total distributions for a basketball game."""
    margin_pts, total_pts = _extract_anchors(picks_list)
    if not margin_pts and not total_pts:
        return None

    mu_total, sig_total = _fit_1d(total_pts, DEFAULT_SIGMA_TOTAL, (10.0, 26.0))
    has_total = bool(total_pts)
    prior_sig_diff = DEFAULT_SIGMA_DIFF
    if has_total and mu_total is not None:
        # Scale variance priors to league pace (e.g. EuroLeague ~160 pts vs high-pace NBA ~230 pts)
        pace_scale = math.sqrt(max(135.0, min(250.0, mu_total)) / 215.0)
        prior_sig_total = min(22.0, max(12.5, DEFAULT_SIGMA_TOTAL * pace_scale))
        prior_sig_diff = min(15.0, max(9.5, DEFAULT_SIGMA_DIFF * pace_scale))
        if len(total_pts) == 1:
            mu_total, sig_total = _fit_1d(total_pts, prior_sig_total, (10.0, 26.0))

    mu_diff, sig_diff = _fit_1d(margin_pts, prior_sig_diff, (7.0, 18.0))

    if mu_diff is None:
        mu_diff = 0.0
    if mu_total is None:
        mu_total = 210.0  # neutral fallback only if no total lines exist at all (we don't use mu_total unless has_total)

    has_margin = bool(margin_pts)
    mu_home = 0.5 * (mu_total + mu_diff) if (has_total and has_margin) else None
    mu_away = 0.5 * (mu_total - mu_diff) if (has_total and has_margin) else None
    sig_team = 0.5 * math.sqrt(sig_total ** 2 + sig_diff ** 2)

    p_home = norm_cdf(mu_diff / sig_diff) if has_margin else None
    return {
        "has_margin": has_margin,
        "has_total": has_total,
        "mu_diff": round(mu_diff, 2) if has_margin else None,
        "sigma_diff": round(sig_diff, 2),
        "mu_total": round(mu_total, 2) if has_total else None,
        "sigma_total": round(sig_total, 2),
        "mu_home": round(mu_home, 2) if mu_home is not None else None,
        "mu_away": round(mu_away, 2) if mu_away is not None else None,
        "sigma_team": round(sig_team, 2),
        "shares": _period_shares(picks_list, mu_total, sig_total) if has_total else {},
        "p_home": round(p_home, 4) if p_home is not None else None,
        "p_away": round(1.0 - p_home, 4) if p_home is not None else None,
        "fair_spread_home": round(-mu_diff, 1) if has_margin else None,
    }


def _scope_scale(prefix_low: str) -> tuple[float, float]:
    """(mean_scale, std_scale) for full game vs 1H / 2H / quarters."""
    if prefix_low.startswith("1h "):
        return 0.495, 1.0 / math.sqrt(2.0)
    if prefix_low.startswith("2h "):
        return 0.505, 1.0 / math.sqrt(2.0)
    if any(prefix_low.startswith(q) for q in ("1q ", "2q ", "3q ", "4q ")):
        return 0.248, 0.5
    return 1.0, 1.0


def predict_label(fit: dict | None, label: str) -> float | None:
    """Return implied Gaussian model probability for a basketball pick label."""
    if not fit:
        return None
    prefix, _, rest = (label or "").partition(": ")
    plow = prefix.lower()
    rlow = rest.strip().lower()
    m_scale, s_scale = _scope_scale(plow)
    share = (fit.get("shares") or {}).get(plow[:2])     # this game's own share of points for the half or quarter
    is_reg_only = "(incl. ot)" not in plow and not any(plow.startswith(x) for x in ("1h ", "2h ", "1q ", "2q ", "3q ", "4q "))

    # Winner (incl. OT)
    if plow.endswith("winner (incl. ot)") or plow == "winner":
        if not fit["has_margin"]:
            return None
        mu_d = fit["mu_diff"] * m_scale
        sig_d = fit["sigma_diff"] * s_scale
        p_h = norm_cdf(mu_d / sig_d)
        if rlow in ("home", "1"):
            return p_h
        if rlow in ("away", "2"):
            return 1.0 - p_h
        return None

    # 1X2 / Draw No Bet
    if plow.endswith("1x2") or plow.endswith("draw no bet"):
        if not fit["has_margin"]:
            return None
        mu_d = fit["mu_diff"] * m_scale
        sig_d = fit["sigma_diff"] * s_scale
        # Regulation tie ~ P(-0.5 < M < 0.5)
        p_a_win = norm_cdf((-0.5 - mu_d) / sig_d)
        p_h_win = 1.0 - norm_cdf((0.5 - mu_d) / sig_d)
        p_tie = max(0.0, 1.0 - p_h_win - p_a_win)
        if rlow in ("home", "1"):
            return p_h_win
        if rlow in ("away", "2"):
            return p_a_win
        if rlow in ("draw", "x") and plow.endswith("1x2"):
            return p_tie
        return None

    # Handicap / Spread
    if "handicap" in plow:
        if not fit["has_margin"]:
            return None
        m = _HCP_RE.match(rest.strip())
        if not m:
            return None
        side, line = m.group(1), float(m.group(2))
        mu_d = fit["mu_diff"] * m_scale
        sig_d = fit["sigma_diff"] * s_scale
        if side == "Home":
            # Win if diff > -line; for whole line, win if diff > -line + 0.5
            thresh = (-line + 0.5) if _is_whole(line) else -line
            return 1.0 - norm_cdf((thresh - mu_d) / sig_d)
        else:
            thresh = (line - 0.5) if _is_whole(line) else line
            return norm_cdf((thresh - mu_d) / sig_d)

    # Team Totals
    if "home total" in plow:
        if fit["mu_home"] is None:
            return None
        m = _OU_RE.match(rest.strip())
        if not m:
            return None
        kind, line = m.group(1), float(m.group(2))
        mu = fit["mu_home"] * (share or m_scale)
        sig = fit["sigma_team"] * s_scale
        if kind == "Over":
            thresh = line + 0.5 if _is_whole(line) else line
            return 1.0 - norm_cdf((thresh - mu) / sig)
        thresh = line - 0.5 if _is_whole(line) else line
        return norm_cdf((thresh - mu) / sig)

    if "away total" in plow:
        if fit["mu_away"] is None:
            return None
        m = _OU_RE.match(rest.strip())
        if not m:
            return None
        kind, line = m.group(1), float(m.group(2))
        mu = fit["mu_away"] * (share or m_scale)
        sig = fit["sigma_team"] * s_scale
        if kind == "Over":
            thresh = line + 0.5 if _is_whole(line) else line
            return 1.0 - norm_cdf((thresh - mu) / sig)
        thresh = line - 0.5 if _is_whole(line) else line
        return norm_cdf((thresh - mu) / sig)

    # Match Totals
    if "total" in plow:
        if not fit["has_total"]:
            return None
        m = _OU_RE.match(rest.strip())
        if not m:
            return None
        kind, line = m.group(1), float(m.group(2))
        # Slightly adjust regulation-only full game total (OT happens ~6% of games adding ~18 pts => ~1.1 pts)
        ot_adj = -1.1 if is_reg_only else 0.0
        mu = fit["mu_total"] * (share or m_scale) + ot_adj
        sig = fit["sigma_total"] * s_scale
        if kind == "Over":
            thresh = line + 0.5 if _is_whole(line) else line
            return 1.0 - norm_cdf((thresh - mu) / sig)
        thresh = line - 0.5 if _is_whole(line) else line
        return norm_cdf((thresh - mu) / sig)

    return None


def edge_vs_model(fit: dict | None, label: str, posted_prob: float | None) -> float | None:
    if not fit or posted_prob is None:
        return None
    mp = predict_label(fit, label)
    if mp is None:
        return None
    return round(mp - posted_prob, 4)


def rank_prob_all(priced: dict, fit: dict | None = None) -> dict[str, float]:
    """Return {label: blended_prob} for ranking basketball picks."""
    if not priced:
        return {}
    if fit is None:
        fit = fit_event([{"label": k, "prob": v.get("prob"), "odds": v.get("odds")} for k, v in priced.items()])
    out = {}
    for k, v in priced.items():
        raw_p = v.get("prob")
        if raw_p is None:
            continue
        mp = predict_label(fit, k) if fit else None
        if mp is not None:
            out[k] = max(0.001, min(0.999, 0.55 * mp + 0.45 * raw_p))
        else:
            out[k] = raw_p
    return out
