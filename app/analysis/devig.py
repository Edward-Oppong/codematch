"""Market Normalization (De-Vigging), Push-Aware Kelly Sizing, and Sample-Size Diagnostics.

Implements the core quantitative sports pricing formulas:
  1. Break-even probability: q = 1 / d, overround S - 1
  2. Market normalization:
       - Proportional: p_i = q_i / S
       - Power: solve sum(q_i^k) = 1 for k >= 1 (captures favourite-longshot bias)
       - Shin (1991/1993): solve for insider fraction z in [0, 1) so probabilities sum to 1
  3. Push-aware fractional Kelly:
       f* = (p * d + p_push - 1) / ((d - 1) * (1 - p_push))
  4. Sample size & t-statistic:
       n = (2.33 * sigma / edge)^2, t = sqrt(n) * mean_ret / sigma
"""
from __future__ import annotations

import math
from typing import Sequence


def break_even(odds: float) -> float | None:
    """Break-even probability q = 1 / d for decimal odds d > 1."""
    if odds is None or odds <= 1.0:
        return None
    return 1.0 / float(odds)


def overround(odds_list: Sequence[float]) -> float | None:
    """Overround S - 1 where S = sum(1 / d_i)."""
    if not odds_list or any(o is None or o <= 1.0 for o in odds_list):
        return None
    return sum(1.0 / float(o) for o in odds_list) - 1.0


def proportional(odds_list: Sequence[float]) -> list[float]:
    """Proportional normalization: p_i = (1 / d_i) / sum(1 / d_j)."""
    invs = [1.0 / float(o) for o in odds_list]
    s = sum(invs)
    if s <= 0:
        n = len(odds_list)
        return [1.0 / n] * n if n else []
    return [x / s for x in invs]


def power(odds_list: Sequence[float], tol: float = 1e-9, max_iter: int = 80) -> list[float]:
    """Power de-vigging: find k >= 1 such that sum((1 / d_i)^k) = 1.

    Accounts for favourite-longshot bias by taking more margin out of longshots
    than favourites. Falls back to proportional if S <= 1.
    """
    n = len(odds_list)
    if n == 0:
        return []
    if n == 1:
        return [1.0]
    invs = [1.0 / float(o) for o in odds_list]
    s = sum(invs)
    if s <= 1.0 + 1e-12:
        return [x / s for x in invs] if s > 0 else [1.0 / n] * n

    lo, hi = 1.0, 1.0
    while sum(q ** hi for q in invs) > 1.0 and hi < 64.0:
        hi *= 2.0

    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        val = sum(q ** mid for q in invs)
        if abs(val - 1.0) <= tol:
            lo = hi = mid
            break
        if val > 1.0:
            lo = mid
        else:
            hi = mid
    k = 0.5 * (lo + hi)
    probs = [q ** k for q in invs]
    tot = sum(probs)
    return [p / tot for p in probs] if tot > 0 else proportional(odds_list)


def _shin_probs(invs: list[float], s: float, z: float) -> list[float]:
    denom = 2.0 * (1.0 - z)
    if denom <= 1e-12:
        return [x / s for x in invs]
    out = []
    for q in invs:
        disc = max(0.0, z * z + 4.0 * (1.0 - z) * (q * q) / s)
        out.append((math.sqrt(disc) - z) / denom)
    return out


def shin(odds_list: Sequence[float], tol: float = 1e-9, max_iter: int = 80) -> list[float]:
    """Shin (1991/1993) de-vigging: solve for insider trading fraction z in [0, 1)
    such that sum(p_i(z)) = 1. Falls back to proportional if S <= 1.
    """
    n = len(odds_list)
    if n == 0:
        return []
    if n == 1:
        return [1.0]
    invs = [1.0 / float(o) for o in odds_list]
    s = sum(invs)
    if s <= 1.0 + 1e-12:
        return [x / s for x in invs] if s > 0 else [1.0 / n] * n

    lo, hi = 0.0, 1.0 - 1e-9
    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        val = sum(_shin_probs(invs, s, mid))
        if abs(val - 1.0) <= tol:
            lo = hi = mid
            break
        # sum(p_i(z)) decreases monotonically with z
        if val > 1.0:
            lo = mid
        else:
            hi = mid
    probs = _shin_probs(invs, s, 0.5 * (lo + hi))
    tot = sum(probs)
    return [p / tot for p in probs] if tot > 0 else proportional(odds_list)


def normalize(odds_list: Sequence[float], method: str = "shin") -> list[float]:
    """Normalize a complete market's decimal odds into true probabilities summing to 1."""
    if not odds_list or any(o is None or o <= 1.0 for o in odds_list):
        return []
    m = (method or "shin").lower()
    if m == "proportional":
        return proportional(odds_list)
    if m == "power":
        return power(odds_list)
    if m == "smart":
        # Near-even 2-way markets agree within tenths of a percent; lopsided / multi-way use Shin
        if len(odds_list) == 2 and max(odds_list) / min(odds_list) < 1.35:
            return proportional(odds_list)
        return shin(odds_list)
    return shin(odds_list)


def compare_methods(odds_list: Sequence[float]) -> dict:
    """Compare Proportional, Power, and Shin de-vigging on a market.
    Returns {overround, proportional, power, shin, max_spread}."""
    if not odds_list or any(o is None or o <= 1.0 for o in odds_list):
        return {}
    p_prop = proportional(odds_list)
    p_pow = power(odds_list)
    p_shin = shin(odds_list)
    spread = max(
        max(abs(a - b) for a, b in zip(p_prop, p_shin)),
        max(abs(a - b) for a, b in zip(p_pow, p_shin)),
    )
    return {
        "overround": sum(1.0 / float(o) for o in odds_list) - 1.0,
        "proportional": p_prop,
        "power": p_pow,
        "shin": p_shin,
        "max_spread": spread,
    }


def kelly_fraction(
    prob: float | None,
    odds: float | None,
    push_prob: float = 0.0,
    fraction: float = 0.25,
    max_kelly: float = 0.05,
) -> float:
    """Push-aware fractional Kelly stake as a bankroll share in [0, max_kelly].

    Exact formula maximizing E[log(bankroll)] with win probability p, push probability q,
    and decimal odds d:
        f* = (p * d + q - 1) / ((d - 1) * (1 - q)) = EV / ((d - 1) * (1 - q))
    """
    if prob is None or odds is None or odds <= 1.0 or not (0.0 < prob < 1.0):
        return 0.0
    q = max(0.0, min(0.95, float(push_prob or 0.0)))
    ev = float(prob) * float(odds) + q - 1.0
    if ev <= 0.0:
        return 0.0
    b = float(odds) - 1.0
    denom = b * max(1e-6, 1.0 - q)
    raw = ev / denom
    frac = max(0.05, min(1.0, float(fraction)))
    return max(0.0, min(float(max_kelly), frac * raw))


def unit_profit_sigma(prob: float, odds: float, push_prob: float = 0.0) -> float:
    """Standard deviation of profit per 1 unit staked."""
    p = max(1e-6, min(1.0 - 1e-6, float(prob)))
    q = max(0.0, min(1.0 - p, float(push_prob or 0.0)))
    l = max(0.0, 1.0 - p - q)
    b = float(odds) - 1.0
    mean = p * b - l
    var = p * (b - mean) ** 2 + q * (0.0 - mean) ** 2 + l * (-1.0 - mean) ** 2
    return math.sqrt(max(1e-9, var))


def sample_size_check(
    edge: float | None = None,
    prob: float = 0.55,
    odds: float = 1.90,
    push_prob: float = 0.0,
    returns: Sequence[float] | None = None,
    z_threshold: float = 2.33,
) -> dict:
    """Section 09 sample-size & significance diagnostics:
      n_required = (2.33 * sigma / edge)^2
      t_stat     = sqrt(n) * mean_ret / sigma
    """
    if returns is not None and len(returns) >= 2:
        n = len(returns)
        mean_r = sum(returns) / n
        var_r = sum((x - mean_r) ** 2 for x in returns) / (n - 1)
        sigma = math.sqrt(max(1e-9, var_r))
        eff_edge = edge if edge is not None else mean_r
        t_stat = (math.sqrt(n) * mean_r / sigma) if sigma > 0 else 0.0
    else:
        n = len(returns) if returns is not None else 0
        sigma = unit_profit_sigma(prob, odds, push_prob=push_prob)
        eff_edge = edge if edge is not None else (prob * odds + push_prob - 1.0)
        t_stat = 0.0

    if eff_edge > 1e-4:
        n_req = int(math.ceil((z_threshold * sigma / eff_edge) ** 2))
    else:
        n_req = None

    return {
        "n": n,
        "sigma": round(sigma, 4),
        "edge": round(eff_edge, 5),
        "n_required": n_req,
        "t_stat": round(t_stat, 3),
        "significant": bool(t_stat >= z_threshold and n >= 10),
    }
