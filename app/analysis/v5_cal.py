"""CodeMatch v5.0 Shared Chronological Probability Calibration & Dynamic Ensemble Weighting.

Strictly out-of-sample (walk-forward): fits temperature scaling T and primary-vs-Elo
blend weight solely from historical predictions whose match outcomes are already known.
"""
from __future__ import annotations

import math


def apply_temp_scale(probs: tuple[float, ...], temp: float = 1.0) -> tuple[float, ...]:
    """Scale categorical probabilities in log-probability space by 1/temp and renormalize.

    - temp > 1.0 softens overconfident tail probabilities toward uniform.
    - temp < 1.0 sharpens underconfident probabilities away from uniform.
    """
    t = max(0.5, min(2.5, float(temp)))
    if abs(t - 1.0) < 1e-6:
        s = sum(probs) or 1.0
        return tuple(round(p / s, 6) for p in probs)
    inv_t = 1.0 / t
    logits = [inv_t * math.log(max(1e-6, min(1.0 - 1e-6, p))) for p in probs]
    mx = max(logits)
    exps = [math.exp(z - mx) for z in logits]
    tot = sum(exps) or 1.0
    return tuple(round(e / tot, 6) for e in exps)


def _cat_logloss(probs: tuple[float, ...], actual_idx: int) -> float:
    return -math.log(max(1e-6, probs[actual_idx]))


def fit_temperature(
    history: list[tuple[tuple[float, ...], int]],
    grid: tuple[float, ...] = (0.80, 0.90, 1.0, 1.10, 1.25, 1.45, 1.70),
    min_samples: int = 15,
    prior_strength: float = 0.004,
) -> float:
    """Choose temperature T minimizing log-loss (with mild shrinkage toward T=1.0)."""
    n = len(history)
    if n < min_samples:
        return 1.0
    best_t = 1.0
    best_loss = float("inf")
    for t in grid:
        loss = 0.0
        for probs, actual in history:
            scaled = apply_temp_scale(probs, t)
            loss += _cat_logloss(scaled, actual)
        avg_loss = (loss / n) + prior_strength * ((t - 1.0) ** 2)
        if avg_loss < best_loss:
            best_loss = avg_loss
            best_t = t
    return best_t


def optimal_blend_weight(
    history: list[tuple[tuple[float, ...] | None, tuple[float, ...] | None, int]],
    weights: tuple[float, ...] = (0.35, 0.50, 0.65, 0.80),
    default: float = 0.65,
    min_samples: int = 15,
) -> float:
    """Select chronological primary-model weight minimizing log-loss against Elo."""
    usable = [(a, b, y) for a, b, y in history if a is not None and b is not None]
    n = len(usable)
    if n < min_samples:
        return default
    best_w = default
    best_loss = float("inf")
    for w in weights:
        loss = 0.0
        for pa, pb, actual in usable:
            blended = tuple(w * x + (1.0 - w) * y for x, y in zip(pa, pb))
            s = sum(blended) or 1.0
            blended = tuple(v / s for v in blended)
            loss += _cat_logloss(blended, actual)
        avg_loss = (loss / n) + 0.002 * ((w - default) ** 2)
        if avg_loss < best_loss:
            best_loss = avg_loss
            best_w = w
    return best_w
