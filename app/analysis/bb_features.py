"""Leak-free Basketball Schedule, Fatigue Loop & Pace/Efficiency Feature Store."""
from __future__ import annotations

import datetime
from collections import deque

from .features import normalize_team


def estimate_possessions(fga: int | None, fta: int | None, orb: int | None, tov: int | None) -> float | None:
    """Dean Oliver standard possession formula: 0.96 * (FGA + 0.44*FTA - ORB + TOV)."""
    if fga is None or fta is None or orb is None or tov is None:
        return None
    poss = 0.96 * (float(fga) + 0.44 * float(fta) - float(orb) + float(tov))
    return poss if poss > 20.0 else None


def compute_fatigue_penalty(rest_days: int | None, games_in_4_days: int, games_in_6_days: int,
                            road_streak: int, is_away: bool) -> float:
    """Expected scoring margin penalty (negative points) from NBA/Euroleague schedule congestion."""
    pen = 0.0
    if rest_days == 1:
        pen -= 2.1       # Back-to-back (0 full days off)
    elif rest_days == 2:
        pen -= 0.25      # Normal 1-day rest baseline slight drag vs well-rested
    if games_in_4_days >= 2:
        pen -= 0.8       # 3rd game in 4 nights
    if games_in_6_days >= 3:
        pen -= 0.6       # 4th game in 6 nights
    if is_away and road_streak >= 2:
        pen -= 0.35 * min(road_streak - 1, 3)
    return round(pen, 3)


def _summarize_history(history: list[dict], before_date: str, is_away: bool) -> dict:
    if not history:
        return {
            "played": 0, "rest_days": None, "is_b2b": False,
            "games_in_4_days": 0, "games_in_6_days": 0, "is_3in4": False, "is_4in6": False,
            "road_streak": 0, "fatigue_pts": 0.0,
            "recent_pts_for": None, "recent_pts_against": None,
            "recent_margin": None, "recent_total": None,
            "avg_pace": None, "avg_ortg": None, "avg_drtg": None,
        }
    ref = datetime.date.fromisoformat(before_date)
    last_dt = datetime.date.fromisoformat(history[-1]["match_date"])
    rest_days = min(max((ref - last_dt).days, 1), 7)

    g4 = sum(1 for h in history if 1 <= (ref - datetime.date.fromisoformat(h["match_date"])).days <= 3)
    g6 = sum(1 for h in history if 1 <= (ref - datetime.date.fromisoformat(h["match_date"])).days <= 5)

    road_streak = 0
    for h in reversed(history):
        if not h["is_home"]:
            road_streak += 1
        else:
            break

    fatigue = compute_fatigue_penalty(rest_days, g4, g6, road_streak, is_away)
    n = len(history)
    pf = sum(h["pf"] for h in history) / n
    pa = sum(h["pa"] for h in history) / n

    paces = [h["pace"] for h in history if h.get("pace")]
    ortgs = [h["ortg"] for h in history if h.get("ortg")]
    drtgs = [h["drtg"] for h in history if h.get("drtg")]

    return {
        "played": n,
        "rest_days": rest_days,
        "is_b2b": rest_days == 1,
        "games_in_4_days": g4,
        "games_in_6_days": g6,
        "is_3in4": g4 >= 2,
        "is_4in6": g6 >= 3,
        "road_streak": road_streak,
        "fatigue_pts": fatigue,
        "recent_pts_for": round(pf, 2),
        "recent_pts_against": round(pa, 2),
        "recent_margin": round(pf - pa, 2),
        "recent_total": round(pf + pa, 2),
        "avg_pace": round(sum(paces) / len(paces), 2) if paces else None,
        "avg_ortg": round(sum(ortgs) / len(ortgs), 2) if ortgs else None,
        "avg_drtg": round(sum(drtgs) / len(drtgs), 2) if drtgs else None,
    }


def team_schedule_context(con, team_name: str, before_date: str, is_away: bool = False,
                          n: int = 10, league_code: str | None = None,
                          cross_competition: bool = True) -> dict:
    """Strictly leak-free schedule, B2B/3-in-4 fatigue, and recent efficiency stats before `before_date`.

    By default `cross_competition=True` tracks rest/B2B across all leagues a club plays in
    (e.g. Euroleague + domestic Liga ACB/BBL) so domestic weekend games properly count toward
    midweek fatigue.
    """
    t = normalize_team(team_name, con, sport_id="sr:sport:2")
    sql = """SELECT * FROM historical_bb_matches
             WHERE match_date < ? AND (home_team = ? OR away_team = ?)"""
    args = [before_date, t, t]
    if league_code and not cross_competition:
        sql += " AND league_code = ?"
        args.append(league_code)
    sql += " ORDER BY match_date DESC, id DESC LIMIT ?"
    args.append(n)
    rows = con.execute(sql, args).fetchall()
    hist = []
    for r in reversed(rows):
        is_home = r["home_team"] == t
        pf = int(r["home_pts"] if is_home else r["away_pts"])
        pa = int(r["away_pts"] if is_home else r["home_pts"])
        hp = estimate_possessions(r["home_fga"], r["home_fta"], r["home_orb"], r["home_tov"])
        ap = estimate_possessions(r["away_fga"], r["away_fta"], r["away_orb"], r["away_tov"])
        pace = 0.5 * (hp + ap) if (hp and ap) else None
        hist.append({
            "match_date": r["match_date"],
            "is_home": is_home,
            "pf": pf,
            "pa": pa,
            "pace": pace,
            "ortg": (100.0 * pf / pace) if pace else None,
            "drtg": (100.0 * pa / pace) if pace else None,
        })
    return _summarize_history(hist, before_date, is_away=is_away)


class ScheduleTracker:
    """Incremental O(1) schedule/fatigue tracker for chronological walk-forward backtests."""

    def __init__(self, maxlen: int = 10):
        self._hist: dict[str, deque] = {}
        self._maxlen = maxlen

    def context(self, team: str, before_date: str, is_away: bool = False) -> dict:
        hist = list(self._hist.get(team, ()))
        return _summarize_history(hist, before_date, is_away=is_away)

    def record(self, row: dict):
        hp = estimate_possessions(row["home_fga"], row["home_fta"], row["home_orb"], row["home_tov"])
        ap = estimate_possessions(row["away_fga"], row["away_fta"], row["away_orb"], row["away_tov"])
        pace = 0.5 * (hp + ap) if (hp and ap) else None
        h_pts, a_pts = int(row["home_pts"]), int(row["away_pts"])

        for team, is_home, pf, pa in (
            (row["home_team"], True, h_pts, a_pts),
            (row["away_team"], False, a_pts, h_pts),
        ):
            dq = self._hist.setdefault(team, deque(maxlen=self._maxlen))
            dq.append({
                "match_date": row["match_date"],
                "is_home": is_home,
                "pf": pf,
                "pa": pa,
                "pace": pace,
                "ortg": (100.0 * pf / pace) if pace else None,
                "drtg": (100.0 * pa / pace) if pace else None,
            })
