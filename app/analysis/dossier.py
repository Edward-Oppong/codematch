"""One game on one sheet, for the AI: how the two teams have played, and what the odds themselves say about the game.

build(): the stats the fetch saved, only the ones that bear on the bets on offer (corners when a corners bet is there, and so on), with a
list of what is missing. found is False when nothing is saved, and the AI is told so.
picture(): the game as SportyBet's own prices see it. The odds already carry form, injuries and news, so this is the main thing to read.
"""
import datetime
import functools
import json

from . import features, goal_log, strength


def _r(x, n=1):
    return round(float(x), n) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _keep(d):
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def _venue(side_stats, group, name, venue):
    """One season average of a team at the venue it plays at now."""
    v = (((side_stats or {}).get(group) or {}).get(name) or {})
    return v.get(venue) if isinstance(v, dict) else None


def _table(st):
    if not st:
        return None
    return _keep({"position": st.get("pos"), "played": st.get("played"), "won": st.get("won"), "drawn": st.get("drawn") or None, "lost": st.get("lost"),
                  "points": st.get("points")})


def _rest(last, start_ms):
    """Whole days between the last match and this one."""
    try:
        d = datetime.datetime.fromtimestamp(start_ms / 1000, datetime.timezone.utc).date() - datetime.date.fromisoformat(last)
        return d.days if 0 <= d.days < 60 else None
    except (TypeError, ValueError):
        return None


def _football(sr, venue, want):
    season, sc, per = sr.get("season_stats") or {}, sr.get("scoring"), sr.get("periods") or {}
    out = {"goals_scored_per_game": _r(season.get("goals_scored_avg"), 2) or _r(sr.get("avg_gf"), 2),
           "goals_conceded_per_game": _r(season.get("goals_conceded_avg"), 2) or _r(sr.get("avg_ga"), 2),
           f"scored_per_{venue}_game": _r(_venue(sc, "scoring", "goalsscoredaverage", venue), 2) or _r(sr.get(f"{venue}_avg_gf"), 2),
           f"conceded_per_{venue}_game": _r(_venue(sc, "conceding", "goalsconcededaverage", venue), 2) or _r(sr.get(f"{venue}_avg_ga"), 2)}
    n = sr.get("n_recent")
    if n:
        for k, name in (("o25_rate", "had_3_or_more_goals"), ("btts_rate", "had_both_teams_scoring"), ("cs_rate", "without_conceding"), ("fts_rate", "without_scoring")):
            if sr.get(k) is not None:
                out[name] = f"{round(sr[k] * n)} of last {n}"
    if "halves" in want:
        p1 = per.get("p1")
        out["first_half_scored_and_conceded"] = [_r(_venue(sc, "scoring", "goalsscoredfirsthalfaverage", "total"), 2),
                                                 _r(_venue(sc, "conceding", "goalsconcededfirsthalfaverage", "total"), 2)] if sc else list(p1) if p1 else None
    if "corners" in want:
        out["corners_per_game"] = _r(season.get("corner_kicks_avg"))
    if "bookings" in want:
        out["cards_per_game"] = _r(season.get("cards_given_avg"))
    if want & {"shots", "corners"}:
        out["shots_on_target_per_game"] = _r(season.get("shots_on_goal_avg"))
    return out


def _basketball(sr, venue, want):
    season, per = sr.get("season_stats") or {}, sr.get("periods") or {}
    out = {"points_per_game": _r(season.get("points_scored_avg")) or _r(sr.get("avg_gf")), "allowed_per_game": _r(season.get("points_allowed_avg")) or _r(sr.get("avg_ga")),
           f"points_per_{venue}_game": _r(sr.get(f"{venue}_avg_gf")), f"allowed_per_{venue}_game": _r(sr.get(f"{venue}_avg_ga"))}
    if want & {"halves", "quarters"} and per:
        out["by_quarter_scored_and_allowed"] = {k.replace("p", "Q"): [_r(v[0]), _r(v[1])] for k, v in per.items() if k in ("p1", "p2", "p3", "p4")}
    return out


def build(con, home, away, sport_id, event_id=None, want=(), start_ms=None):
    """The stats sheet of one game. want: the kinds of bet on offer ('corners', 'bookings', 'halves', 'quarters', 'shots', 'goals')."""
    try:
        sr = features.sportradar_match_context(con, home, away, sport_id=sport_id, event_id=event_id) or {}
    except Exception:
        return {"found": False}
    bb, want, out, missing = sport_id == "sr:sport:2", set(want), {}, []
    intel = sr.get("match_intel") or {}
    for side in ("home", "away"):
        t = sr.get(side) or {}
        if not (t.get("found") or t.get("standing") or t.get("season_stats")):
            missing.append(f"every stat of the {side} team")
            continue
        s = strength.of(con, t.get("team_id"))
        d = {"last_results_newest_last": t.get("recent_wdl") or None, "table": _table(t.get("standing")),
             **(_basketball if bb else _football)(t, side, want),
             "strength": f"{s['rating']}, number {s['rank']} of {s['of']} in the league (1500 is average)" if s else None,
             "days_since_last_game": _rest(t.get("last_match_date"), start_ms)}
        if bb and d["days_since_last_game"] == 1:
            d["second_game_in_two_days"] = True
        names = [str(m.get("name") or m.get("player") or m)[:40] if isinstance(m, dict) else str(m)[:40] for m in ((intel.get("missing_stars") or {}).get(side) or [])][:4]
        d["not_in_the_named_lineup"] = names
        if not bb and "players" in want and t.get("team_id"):
            d["scorers"] = goal_log.scorers(con, t["team_id"], t.get("top_scorers"))
        after = goal_log.next_game(con, home if side == "home" else away, start_ms, sport_id)
        if after:
            d["next_game"] = f"{after['competition']}, in {after['in_days']} day{'s' if after['in_days'] != 1 else ''}"
        d = _keep(d)
        out[side] = d
        for k, name in (("last_results_newest_last", "recent results"), ("table", "league table"), ("strength", "strength")):
            if k not in d:
                missing.append(f"{name} of the {side} team")
    h2h = sr.get("h2h_summary")
    if h2h and (h2h.get("total") or 0) >= 1:
        rates = sr.get("h2h_rates") or {}
        out["meetings_last_2_years"] = _keep({"games": h2h["total"], "home_team_won": h2h.get("home_wins"), "draws": h2h.get("draws"), "away_team_won": h2h.get("away_wins"),
                                              ("points_per_game" if bb else "goals_per_game"): _r(rates.get("avg_goals"))})
    if not (out.get("home") or out.get("away")):
        return {"found": False}
    if missing:
        out["missing"] = missing
    out["found"] = True
    return out


@functools.lru_cache(maxsize=512)
def _picture(event_id, saved_at, bb, picks_json):
    picks = [{"label": l, "prob": p, "odds": o} for l, p, o in json.loads(picks_json)]
    chance = {x["label"]: x["prob"] for x in picks}
    pct = lambda *names: next((round(100 * chance[n]) for n in names if n in chance), None)
    if bb:
        from . import basketball_model
        f = basketball_model.fit_event(picks)
        if not f:
            return None
        lead = f.get("mu_diff")
        out = {"home_win_pct": round(100 * f["p_home"]) if f.get("p_home") is not None else None}
        if f.get("has_margin") and lead is not None:
            out["expected_winner"] = f"{'home' if lead > 0 else 'away'} team by about {abs(lead):.0f}"
        if f.get("has_total"):
            out["expected_total_points"] = round(f["mu_total"])
            if f.get("has_margin"):
                out["expected_score"] = f"{f['mu_home']:.0f} to {f['mu_away']:.0f}"
        return _keep(out)
    from . import poisson
    f = poisson.fit_event(picks)
    out = {"home_win_pct": pct("1X2: Home"), "draw_pct": pct("1X2: Draw"), "away_win_pct": pct("1X2: Away"),
           "three_or_more_goals_pct": pct("Total: Over 2.5"), "both_teams_score_pct": pct("BTTS: Yes")}
    if f:
        m = poisson._score_matrix(f["lh"], f["la"])
        top = sorted(((m[i][j], i, j) for i in range(7) for j in range(7)), reverse=True)[:3]
        out.update(expected_goals_home=round(f["lh"], 1), expected_goals_away=round(f["la"], 1), likeliest_scores=[f"{i}:{j}" for _, i, j in top])
    return _keep(out)


_READ = {False: ("1X2: %", "Total: Over%", "Total: Under%", "BTTS: %"), True: None}


def picture(con, event_id, sport_id):
    """What the odds of the whole game say, as a small set of numbers, or None."""
    bb = sport_id == "sr:sport:2"
    row = con.execute("SELECT saved_at FROM priced_at WHERE event_id=?", (event_id,)).fetchone()
    if not row:
        return None
    q = "SELECT label, prob, odds FROM picks WHERE event_id=? AND prob IS NOT NULL"
    args = [event_id]
    if bb:
        q += " AND family IN ('lines','totals')"
    else:
        q += " AND family='goals' AND (" + " OR ".join("label LIKE ?" for _ in _READ[False]) + ")"
        args += _READ[False]
    picks = sorted((r["label"], r["prob"], r["odds"]) for r in con.execute(q, args))
    try:
        return _picture(event_id, row["saved_at"], bb, json.dumps(picks)) if picks else None
    except Exception:
        return None                                # an odd set of prices must never stop a review


def diagnose(con, home, away, sport_id):
    """Why a game has no stats: for each team, whether a team record was found and the closest names that are saved,
    so a name mismatch (for example 'Man Utd' against 'Manchester United') can be fixed with one tap."""
    import difflib
    names = [r["team_name"] for r in con.execute("SELECT team_name FROM team_form_cache").fetchall()]
    out = []
    for team in (home, away):
        found = bool(features.sportradar_form(con, team, sport_id=sport_id).get("found"))
        close = [] if found else difflib.get_close_matches(team, names, n=3, cutoff=0.45)
        out.append({"team": team, "found": found, "close": close})
    return out
