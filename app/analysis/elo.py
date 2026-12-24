"""Independent Elo Rating Engine for football (CodeMatch 3.0 — Phase 2).

Computes team Elo ratings chronologically from `historical_matches` strictly before
`before_date`, using zero bookmaker odds.
"""
import math

from .features import normalize_team

BASE_ELO = 1500.0
HOME_ADV = 65.0
K_BASE = 24.0


def _expected_score(diff: float) -> float:
    return 1.0 / (1.0 + 10.0 ** (-diff / 400.0))


def _k_factor(goal_diff: int) -> float:
    gd = abs(goal_diff)
    if gd <= 1:
        return K_BASE
    if gd == 2:
        return K_BASE * 1.5
    return K_BASE * (1.75 + (gd - 3) * 0.125)


def estimate_home_adv(con, league_code: str | None = None, before_date: str | None = None) -> float:
    """Estimate league-specific Elo home advantage from historical home vs away results."""
    if con is None:
        return HOME_ADV
    clauses = []
    params = []
    if league_code:
        clauses.append("league_code = ?")
        params.append(league_code)
    if before_date:
        clauses.append("match_date < ?")
        params.append(before_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(f"SELECT fthg, ftag FROM historical_matches {where}", params).fetchall()
    if len(rows) < 15:
        return HOME_ADV
    pts_h = sum(1.0 if r["fthg"] > r["ftag"] else (0.5 if r["fthg"] == r["ftag"] else 0.0) for r in rows)
    p_h = min(max(pts_h / len(rows), 0.35), 0.72)
    # Elo rating difference corresponding to empirical home expected score
    est = -400.0 * math.log10((1.0 / p_h) - 1.0)
    # Shrink toward global HOME_ADV for smaller samples
    w = len(rows) / (len(rows) + 40.0)
    blended = w * est + (1.0 - w) * HOME_ADV
    return round(min(max(blended, 30.0), 110.0), 2)


def regress_ratings(ratings: dict[str, float], factor: float = 0.25) -> None:
    """Offseason mean reversion toward BASE_ELO across season boundaries."""
    keep = 1.0 - max(0.0, min(1.0, factor))
    for k in list(ratings):
        ratings[k] = keep * ratings[k] + (1.0 - keep) * BASE_ELO


def blend_home_adv(pts_h: float, n_games: int) -> float:
    """Chronological home advantage computed strictly from prior games."""
    if n_games < 15:
        return HOME_ADV
    p_h = min(max(pts_h / n_games, 0.35), 0.72)
    est = -400.0 * math.log10((1.0 / p_h) - 1.0)
    w = n_games / (n_games + 40.0)
    blended = w * est + (1.0 - w) * HOME_ADV
    return round(min(max(blended, 30.0), 110.0), 2)


def compute_ratings(
    con,
    league_code: str | None = None,
    before_date: str | None = None,
    home_adv: float | None = None,
) -> dict[str, float]:
    """Replay historical matches chronologically to compute current Elo ratings."""
    h_adv = home_adv if home_adv is not None else estimate_home_adv(con, league_code, before_date)
    clauses = []
    params = []
    if league_code:
        clauses.append("league_code = ?")
        params.append(league_code)
    if before_date:
        clauses.append("match_date < ?")
        params.append(before_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(
        f"SELECT season, home_team, away_team, fthg, ftag FROM historical_matches {where} ORDER BY match_date ASC, id ASC",
        params,
    ).fetchall()

    ratings: dict[str, float] = {}
    prev_season = None
    for r in rows:
        seas = r["season"]
        if prev_season is not None and seas != prev_season:
            regress_ratings(ratings, 0.25)
        prev_season = seas
        h, a = r["home_team"], r["away_team"]
        rh = ratings.get(h, BASE_ELO)
        ra = ratings.get(a, BASE_ELO)
        exp_h = _expected_score((rh + h_adv) - ra)
        gd = r["fthg"] - r["ftag"]
        actual_h = 1.0 if gd > 0 else (0.5 if gd == 0 else 0.0)
        k = _k_factor(gd)
        delta = k * (actual_h - exp_h)
        ratings[h] = rh + delta
        ratings[a] = ra - delta
    return ratings


def predict_1x2(
    ratings: dict[str, float],
    home_team: str,
    away_team: str,
    con=None,
    home_adv: float = HOME_ADV,
) -> tuple[float, float, float]:
    """Convert Elo difference into independent (p_home, p_draw, p_away) probabilities."""
    h = normalize_team(home_team, con)
    a = normalize_team(away_team, con)
    rh = ratings.get(h, BASE_ELO)
    ra = ratings.get(a, BASE_ELO)
    diff = (rh + home_adv) - ra
    exp_h = _expected_score(diff)
    # Draw probability peaks around ~0.27 when teams are evenly matched (diff=0)
    # and decays smoothly as one side becomes heavily favoured.
    p_draw = 0.27 * math.exp(-((diff / 350.0) ** 2))
    p_home = max(0.001, exp_h - 0.5 * p_draw)
    p_away = max(0.001, (1.0 - exp_h) - 0.5 * p_draw)
    s = p_home + p_draw + p_away
    return round(p_home / s, 5), round(p_draw / s, 5), round(p_away / s, 5)
