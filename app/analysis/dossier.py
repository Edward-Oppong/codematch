"""A short stats sheet for one game, in plain facts, for the Groq judge.
Built from what the fetch already stored (form, table position, head to head, missing players). If the app holds
nothing for the game, found is False and Groq is told so."""
from . import features


def _side(sr):
    if not sr:
        return {}
    out = {}
    if sr.get("recent_wdl"):
        out["recent_results_newest_last"] = sr["recent_wdl"]
    for k, name in (("form_5", "form_index_5"), ("league_pos", "league_position")):
        if sr.get(k) is not None:
            out[name] = sr[k]
    st = sr.get("standing") or {}
    for k in ("played", "points", "won", "drawn", "lost"):
        if isinstance(st.get(k), (int, float)):
            out[k] = st[k]
    return out


def build(con, home, away, sport_id, event_id=None):
    try:
        sr = features.sportradar_match_context(con, home, away, sport_id=sport_id, event_id=event_id) or {}
    except Exception:
        return {"found": False}
    d = {"home": _side(sr.get("home")), "away": _side(sr.get("away"))}
    h2h = sr.get("h2h_summary")
    if h2h and (h2h.get("total") or 0) >= 1:
        d["head_to_head"] = {**h2h, **{k: v for k, v in (sr.get("h2h_rates") or {}).items()}}
    intel = sr.get("match_intel") or {}
    missing = intel.get("missing_stars") or {}
    for side in ("home", "away"):
        names = [str(m.get("name") or m.get("player") or m)[:40] for m in (missing.get(side) or [])][:4]
        if names:
            d[side]["missing_key_players"] = names
    ref = intel.get("referee")
    if isinstance(ref, dict) and ref.get("name"):
        d["referee"] = str(ref["name"])[:40]
    facts = [str(f)[:120] for f in (intel.get("funfacts") or []) if isinstance(f, (str, int, float))][:3]
    if facts:
        d["facts"] = facts
    d = {k: v for k, v in d.items() if v}
    d["found"] = bool(d.get("home") or d.get("away") or d.get("head_to_head"))
    return d if d["found"] else {"found": False}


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
