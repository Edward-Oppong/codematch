"""Independent Basketball Margin-of-Victory (MOV) Elo Rating Engine."""
from __future__ import annotations

import math

from . import basketball_model
from .features import normalize_team

BASE_ELO = 1500.0
HOME_ADV = 85.0      # ~3.0 points home court advantage
ELO_PER_PT = 28.0    # ~28 Elo points = 1 point spread
K_BASE = 20.0


def expected_win_prob(elo_diff: float) -> float:
    return 1.0 / (1.0 + 10.0 ** (-elo_diff / 400.0))


def mov_k_factor(margin: int, winner_elo_diff: float) -> float:
    """FiveThirtyEight-style basketball MOV multiplier preventing favorite autocorrelation bias."""
    mov = abs(margin)
    mult = ((mov + 3.0) ** 0.8) / (7.5 + 0.006 * max(0.0, winner_elo_diff))
    return K_BASE * mult


def estimate_home_adv(con, league_code: str | None = None, before_date: str | None = None) -> float:
    if con is None:
        return HOME_ADV
    clauses, params = [], []
    if league_code:
        clauses.append("league_code = ?")
        params.append(league_code)
    if before_date:
        clauses.append("match_date < ?")
        params.append(before_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(f"SELECT home_pts, away_pts FROM historical_bb_matches {where}", params).fetchall()
    if len(rows) < 20:
        return HOME_ADV
    p_h = sum(1.0 for r in rows if r["home_pts"] > r["away_pts"]) / len(rows)
    p_h = min(max(p_h, 0.45), 0.72)
    est = -400.0 * math.log10((1.0 / p_h) - 1.0)
    w = len(rows) / (len(rows) + 50.0)
    blended = w * est + (1.0 - w) * HOME_ADV
    return round(min(max(blended, 40.0), 130.0), 2)


def update_pair(ratings: dict[str, float], home: str, away: str, home_pts: int, away_pts: int,
                home_adv: float = HOME_ADV) -> None:
    rh = ratings.get(home, BASE_ELO)
    ra = ratings.get(away, BASE_ELO)
    diff = (rh + home_adv) - ra
    exp_h = expected_win_prob(diff)
    margin = int(home_pts) - int(away_pts)
    act_h = 1.0 if margin > 0 else (0.5 if margin == 0 else 0.0)
    winner_diff = diff if margin >= 0 else -diff
    delta = mov_k_factor(margin, winner_diff) * (act_h - exp_h)
    ratings[home] = rh + delta
    ratings[away] = ra - delta


def regress_ratings(ratings: dict[str, float], factor: float = 0.30) -> None:
    """Offseason mean reversion toward BASE_ELO to account for roster/coaching turnover."""
    keep = 1.0 - max(0.0, min(1.0, factor))
    for k in list(ratings):
        ratings[k] = keep * ratings[k] + (1.0 - keep) * BASE_ELO


def blend_home_adv(h_wins: int, h_games: int) -> float:
    """Chronological home-court Elo advantage estimated strictly from games already played."""
    if h_games < 20:
        return HOME_ADV
    p_h = min(max(h_wins / h_games, 0.45), 0.72)
    est = -400.0 * math.log10((1.0 / p_h) - 1.0)
    w = h_games / (h_games + 50.0)
    blended = w * est + (1.0 - w) * HOME_ADV
    return round(min(max(blended, 40.0), 130.0), 2)


def compute_ratings(con, league_code: str | None = None, before_date: str | None = None,
                    home_adv: float | None = None) -> dict[str, float]:
    clauses, params = [], []
    if league_code:
        clauses.append("league_code = ?")
        params.append(league_code)
    if before_date:
        clauses.append("match_date < ?")
        params.append(before_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(
        f"SELECT season, home_team, away_team, home_pts, away_pts FROM historical_bb_matches {where} ORDER BY match_date ASC, id ASC",
        params,
    ).fetchall()
    h_adv = home_adv if home_adv is not None else estimate_home_adv(con, league_code, before_date)
    ratings: dict[str, float] = {}
    prev_season = None
    for r in rows:
        seas = r["season"]
        if prev_season is not None and seas != prev_season:
            regress_ratings(ratings, 0.30)
        prev_season = seas
        update_pair(ratings, r["home_team"], r["away_team"], r["home_pts"], r["away_pts"], home_adv=h_adv)
    return ratings


def predict_match(ratings: dict[str, float], home_team: str, away_team: str, con=None,
                  home_adv: float = HOME_ADV, home_fatigue: float = 0.0, away_fatigue: float = 0.0,
                  sigma_diff: float = 12.0) -> dict:
    h = normalize_team(home_team, con, sport_id="sr:sport:2") if con is not None else home_team
    a = normalize_team(away_team, con, sport_id="sr:sport:2") if con is not None else away_team
    rh = ratings.get(h, BASE_ELO)
    ra = ratings.get(a, BASE_ELO)
    net_fatigue_elo = (home_fatigue - away_fatigue) * ELO_PER_PT
    elo_diff = (rh + home_adv) - ra + net_fatigue_elo
    exp_diff = elo_diff / ELO_PER_PT
    # Use Logistic probability matching Elo's update equation (avoids Normal tail mismatch on big spreads)
    p_home = expected_win_prob(elo_diff)
    p_home = min(max(p_home, 0.01), 0.99)
    return {
        "elo_home": round(rh, 1),
        "elo_away": round(ra, 1),
        "exp_diff": round(exp_diff, 3),
        "p_home": round(p_home, 5),
        "p_away": round(1.0 - p_home, 5),
    }
