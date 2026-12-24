"""Correlation-Aware Accumulator Intelligence (CodeMatch 3.0 — Phase 4).

Evaluates accumulators using independent model probabilities, same-match joint
probabilities (bitmask contradictions/implications + Dixon-Coles score matrix),
Expected Value (EV = joint_prob * total_odds - 1), and portfolio constraints.
"""
import math
from collections import defaultdict

from . import markets, poisson


def _leg_prob(leg: dict) -> float | None:
    p = leg.get("model_prob")
    if p is None:
        p = leg.get("rank_prob")
    if p is None:
        p = leg.get("prob")
    return float(p) if p is not None else None


def same_match_joint_prob(legs: list[dict], fit: dict | None = None) -> tuple[float, str]:
    """Compute joint probability for 1+ legs on the same match.
    Returns (joint_prob, method) where method is 'single', 'contradiction',
    'exact_implication', 'dc_matrix', or 'independent_estimate'.
    """
    if len(legs) == 1:
        p = _leg_prob(legs[0])
        return (p if p is not None else 0.0), "single"

    # 1. Bitmask check for logical contradictions / implications
    infos = []
    for l in legs:
        mid = l.get("market_id") or (l.get("sel") or {}).get("marketId")
        spec = l.get("specifier") if l.get("specifier") is not None else (l.get("sel") or {}).get("specifier", "")
        pick = l.get("pick") or l.get("label", "").split(": ", 1)[-1]
        names = tuple((l.get("match") or " v ").split(" v ", 1))
        names = (names + ("",))[:2]
        info = markets.leg_info(str(mid), str(spec or ""), str(pick), names) if mid else None
        infos.append(info)

    if all(infos) and len({i["family"] for i in infos}) == 1 and not any(i["push"] for i in infos):
        both = infos[0]["win"]
        for i in infos[1:]:
            both &= i["win"]
        if both == 0:
            return 0.0, "contradiction"
        probs = [_leg_prob(l) for l in legs]
        inside = [p for i, p in zip(infos, probs) if i["win"] == both and p is not None]
        if inside:
            return min(inside), "exact_implication"

    # 2. Direct Dixon-Coles full-time score-matrix intersection via label predicates
    if fit:
        preds = []
        for l in legs:
            lbl = l.get("label") or l.get("pick") or ""
            # Strip prefix if "1X2: Home" -> "home", or "Total: Over 1.5" -> "over 1.5"
            out = lbl.split(": ", 1)[1] if ": " in lbl else lbl
            fn = poisson._combo_part_pred(out)
            if fn is None:
                preds = []
                break
            preds.append(fn)
        if preds:
            mat = poisson._score_matrix(fit["lh"], fit["la"])
            joint = sum(
                mat[i][j]
                for i in range(poisson.MAX_GOALS + 1)
                for j in range(poisson.MAX_GOALS + 1)
                if all(fn(i, j) for fn in preds)
            )
            if joint == 0.0:
                return 0.0, "contradiction"
            return round(joint, 5), "dc_matrix"

    probs = [_leg_prob(l) for l in legs]
    if any(p is None for p in probs):
        return 0.0, "missing_prob"
    return math.prod(probs), "independent_estimate"


def evaluate_acca(legs: list[dict], fits_by_event: dict[str, dict] | None = None) -> dict | None:
    """Evaluate an accumulator's joint probability, total odds, EV, and Quarter-Kelly stake."""
    if not legs:
        return None
    fits_by_event = fits_by_event or {}
    groups = defaultdict(list)
    for l in legs:
        eid = l.get("event_id") or f'{l.get("home_team", "")}_v_{l.get("away_team", "")}_{l.get("match_date", "")}'
        groups[eid].append(l)

    total_odds = math.prod(float(l["odds"]) for l in legs)
    joint_prob = 1.0
    methods = []
    for eid, ls in groups.items():
        p_unit, how = same_match_joint_prob(ls, fit=fits_by_event.get(eid))
        joint_prob *= p_unit
        methods.append(how)

    ev = joint_prob * total_odds - 1.0
    b = total_odds - 1.0
    raw_kelly = (b * joint_prob - (1.0 - joint_prob)) / b if b > 0 and joint_prob > 0 else 0.0
    kelly_frac = max(0.0, min(0.03, 0.25 * raw_kelly)) if raw_kelly > 0 else 0.0

    return {
        "n_legs": len(legs),
        "n_matches": len(groups),
        "total_odds": round(total_odds, 3),
        "joint_prob": round(joint_prob, 5),
        "ev": round(ev, 5),
        "kelly_frac": round(kelly_frac, 5),
        "has_same_match": len(groups) < len(legs),
        "methods": methods,
        "prob_basis": (
            "independent_estimate"
            if len(groups) > 1 or "independent_estimate" in methods
            else methods[0]
        ),
        "assumes_cross_match_independence": len(groups) > 1,
    }


def build_ev_acca(
    candidates: list[dict],
    max_legs: int = 4,
    min_legs: int = 2,
    min_ev: float = 0.02,
    min_prob: float = 0.45,
    max_per_league: int = 2,
    max_total_odds: float = 15.0,
    target_odds: float | None = None,
    objective: str = "max_ev",
) -> dict:
    """Build an accumulator under one of 5 explicit objectives:
    - 'max_ev': highest EV per leg
    - 'max_prob': highest joint probability (ignoring min_ev if target_odds is set, or subject to min_ev='max_prob_min_ev')
    - 'max_prob_min_ev': highest probability subject to ev >= min_ev
    - 'risk_adjusted': highest Sharpe-like EV / sqrt(variance) ratio
    - 'min_correlation': spreads across distinct leagues and match dates
    Returns {'legs': [], 'summary': None, 'reason': ...} if constraints cannot be met.
    """
    eff_min_ev = -1.0 if objective == "max_prob" else min_ev
    usable = []
    for c in candidates:
        p = _leg_prob(c)
        odds = float(c.get("odds") or 0.0)
        if p is None or odds <= 1.0 or p < min_prob:
            continue
        ev = p * odds - 1.0
        if ev < eff_min_ev:
            continue
        var = max(1e-6, p * ((odds - 1.0) ** 2) + (1.0 - p))
        sharpe = ev / math.sqrt(var)
        usable.append({**c, "_p": p, "_ev": ev, "_sharpe": sharpe})

    if objective in ("max_prob", "max_prob_min_ev"):
        usable.sort(key=lambda c: (-c["_p"], -c["_ev"]))
    elif objective == "risk_adjusted":
        usable.sort(key=lambda c: (-c["_sharpe"], -c["_p"]))
    else:
        usable.sort(key=lambda c: (-c["_ev"], -c["_p"]))

    chosen = []
    used_events = set()
    used_dates = set()
    league_counts = defaultdict(int)
    cur_odds = 1.0
    for c in usable:
        eid = c.get("event_id") or f'{c.get("home_team", "")}_v_{c.get("away_team", "")}_{c.get("match_date", "")}'
        lg = c.get("league_code") or c.get("tournament") or "unknown"
        mdate = c.get("match_date") or ""
        if eid in used_events:
            continue
        cap_lg = 1 if objective == "min_correlation" else max_per_league
        if cap_lg and league_counts[lg] >= cap_lg:
            continue
        if objective == "min_correlation" and mdate and mdate in used_dates:
            continue
        if max_total_odds and chosen and cur_odds * float(c["odds"]) > max_total_odds:
            continue
        used_events.add(eid)
        if mdate:
            used_dates.add(mdate)
        league_counts[lg] += 1
        cur_odds *= float(c["odds"])
        chosen.append({k: v for k, v in c.items() if not k.startswith("_")})
        if target_odds and cur_odds >= target_odds and len(chosen) >= min_legs:
            break
        if len(chosen) >= max_legs:
            break

    if len(chosen) < min_legs:
        return {"legs": [], "summary": None, "reason": "insufficient qualifying legs"}
    if target_odds and cur_odds < target_odds:
        return {"legs": [], "summary": None, "reason": f"cannot reach target odds {target_odds:.2f} under constraints"}

    summary = evaluate_acca(chosen)
    if summary and ("contradiction" in summary["methods"] or "missing_prob" in summary["methods"]):
        return {"legs": [], "summary": None, "reason": "invalid leg combination"}
    if summary:
        summary["objective"] = objective
    return {"legs": chosen, "summary": summary}
