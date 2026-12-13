"""Chronological, leak-free feature store for CodeMatch 3.0.

All features for a match on `before_date` (ISO YYYY-MM-DD) are computed strictly
from historical_matches with `match_date < before_date`.
"""
import datetime
import re


_STRIP_SUFFIX = re.compile(r"\b(fc|cf|sc|ac|afc)\b", re.I)

# Common cross-source aliases (SportyBet / UEFA <-> football-data.co.uk)
COMMON_ALIASES = {
    "manchester united": "Man United",
    "manchester utd": "Man United",
    "man utd": "Man United",
    "manchester city": "Man City",
    "man city": "Man City",
    "tottenham hotspur": "Tottenham",
    "spurs": "Tottenham",
    "wolverhampton wanderers": "Wolves",
    "wolverhampton": "Wolves",
    "newcastle united": "Newcastle",
    "west ham united": "West Ham",
    "brighton and hove albion": "Brighton",
    "brighton & hove albion": "Brighton",
    "nottingham forest": "Nott'm Forest",
    "nottm forest": "Nott'm Forest",
    "leicester city": "Leicester",
    "leeds united": "Leeds",
    "bayern munich": "Bayern Munich",
    "fc bayern munich": "Bayern Munich",
    "fc bayern munchen": "Bayern Munich",
    "borussia dortmund": "Dortmund",
    "bayer leverkusen": "Leverkusen",
    "rb leipzig": "RB Leipzig",
    "atletico madrid": "Ath Madrid",
    "athletic bilbao": "Ath Bilbao",
    "athletic club": "Ath Bilbao",
    "real sociedad": "Sociedad",
    "inter milan": "Inter",
    "internazionale": "Inter",
    "ac milan": "Milan",
    "paris saint-germain": "Paris SG",
    "paris saint germain": "Paris SG",
    "psg": "Paris SG",
}

BB_COMMON_ALIASES = {
    "la clippers": "Los Angeles Clippers",
    "l.a. clippers": "Los Angeles Clippers",
    "los angeles clippers": "Los Angeles Clippers",
    "la lakers": "Los Angeles Lakers",
    "l.a. lakers": "Los Angeles Lakers",
    "los angeles lakers": "Los Angeles Lakers",
    "oklahoma city": "Oklahoma City Thunder",
    "golden state": "Golden State Warriors",
    "ny knicks": "New York Knicks",
    "new york": "New York Knicks",
    "san antonio": "San Antonio Spurs",
    "new orleans": "New Orleans Pelicans",
    "anadolu efes sk": "Anadolu Efes",
    "anadolu efes istanbul": "Anadolu Efes",
    "fenerbahce beko": "Fenerbahce",
    "fenerbahce beko istanbul": "Fenerbahce",
    "fc bayern munich basketball": "Bayern Munich",
    "fc bayern basketball": "Bayern Munich",
    "fc barcelona basquet": "Barcelona",
    "real madrid baloncesto": "Real Madrid",
    "olympiacos piraeus": "Olympiacos",
    "panathinaikos aktor": "Panathinaikos",
    "maccabi playtika tel aviv": "Maccabi Tel Aviv",
    "virtus segafredo bologna": "Virtus Bologna",
    "ea7 emporio armani milan": "Olimpia Milano",
}


def normalize_team(name: str, con=None, sport_id: str | None = None) -> str:
    """Resolve team name via sport-scoped aliases, built-in aliases, and suffix cleanup."""
    raw = " ".join((name or "").split())
    if not raw:
        return ""
    if con is not None:
        if sport_id:
            try:
                row = con.execute(
                    "SELECT canonical_name FROM team_aliases_sport WHERE lower(alias) = lower(?) AND sport_id = ?",
                    (raw, sport_id),
                ).fetchone()
                if row:
                    return row["canonical_name"]
            except Exception:
                pass
        if sport_id in (None, "sr:sport:1"):
            row = con.execute(
                "SELECT canonical_name FROM team_aliases WHERE lower(alias) = lower(?)",
                (raw,),
            ).fetchone()
            if row:
                return row["canonical_name"]

    low = raw.lower()
    if sport_id == "sr:sport:2":
        if low in BB_COMMON_ALIASES:
            return BB_COMMON_ALIASES[low]
        if con is not None:
            hit = con.execute(
                """SELECT home_team FROM historical_bb_matches
                   WHERE lower(home_team) = lower(?)
                   LIMIT 1""",
                (raw,),
            ).fetchone()
            if hit:
                return hit["home_team"]
        return raw

    if low in COMMON_ALIASES:
        return COMMON_ALIASES[low]
    cleaned = _STRIP_SUFFIX.sub("", raw)
    cleaned = " ".join(cleaned.split()) or raw
    if cleaned.lower() in COMMON_ALIASES:
        return COMMON_ALIASES[cleaned.lower()]
    if con is not None:
        hit = con.execute(
            """SELECT home_team FROM historical_matches
               WHERE lower(home_team) = lower(?) OR lower(home_team) = lower(?)
               LIMIT 1""",
            (raw, cleaned),
        ).fetchone()
        if hit:
            return hit["home_team"]
    return cleaned


def add_team_alias(con, alias: str, canonical_name: str) -> None:
    """Store a mapping from a bookmaker/source alias to a canonical team name."""
    con.execute(
        "INSERT OR REPLACE INTO team_aliases(alias, canonical_name) VALUES(?, ?)",
        (alias.strip(), canonical_name.strip()),
    )
    con.commit()


def _parse_iso(d: str) -> datetime.date:
    return datetime.date.fromisoformat(d)


def team_form(con, team: str, before_date: str, n: int = 5, venue: str | None = None) -> dict:
    """Rolling form for `team` from the last `n` matches strictly before `before_date`.
    venue: None (all matches), 'home' (only home matches), or 'away' (only away matches)."""
    canon = normalize_team(team, con)
    if venue == "home":
        sql = """SELECT * FROM historical_matches
                 WHERE home_team = ? AND match_date < ?
                 ORDER BY match_date DESC LIMIT ?"""
        params = (canon, before_date, n)
    elif venue == "away":
        sql = """SELECT * FROM historical_matches
                 WHERE away_team = ? AND match_date < ?
                 ORDER BY match_date DESC LIMIT ?"""
        params = (canon, before_date, n)
    else:
        sql = """SELECT * FROM historical_matches
                 WHERE (home_team = ? OR away_team = ?) AND match_date < ?
                 ORDER BY match_date DESC LIMIT ?"""
        params = (canon, canon, before_date, n)

    rows = con.execute(sql, params).fetchall()
    if not rows:
        return {
            "played": 0, "gf_avg": None, "ga_avg": None, "pts_avg": None,
            "shots_avg": None, "sot_avg": None, "corners_avg": None, "rest_days": None,
        }

    gf = ga = pts = 0
    shots, sot, corners = [], [], []
    for r in rows:
        is_home = r["home_team"] == canon
        g_for = r["fthg"] if is_home else r["ftag"]
        g_ag = r["ftag"] if is_home else r["fthg"]
        gf += g_for
        ga += g_ag
        pts += 3 if g_for > g_ag else (1 if g_for == g_ag else 0)

        s_val = r["hs"] if is_home else r["as_"]
        if s_val is not None:
            shots.append(s_val)
        st_val = r["hst"] if is_home else r["ast"]
        if st_val is not None:
            sot.append(st_val)
        c_val = r["hc"] if is_home else r["ac"]
        if c_val is not None:
            corners.append(c_val)

    k = len(rows)
    last_date = _parse_iso(rows[0]["match_date"])
    target_date = _parse_iso(before_date)
    rest_days = max(0, (target_date - last_date).days)

    return {
        "played": k,
        "gf_avg": round(gf / k, 4),
        "ga_avg": round(ga / k, 4),
        "pts_avg": round(pts / k, 4),
        "shots_avg": round(sum(shots) / len(shots), 4) if shots else None,
        "sot_avg": round(sum(sot) / len(sot), 4) if sot else None,
        "corners_avg": round(sum(corners) / len(corners), 4) if corners else None,
        "rest_days": rest_days,
    }


def league_baseline(con, league_code: str, before_date: str) -> dict:
    """Average home/away goals in `league_code` strictly prior to `before_date`."""
    row = con.execute(
        """SELECT COUNT(*) AS n, AVG(fthg) AS avg_hg, AVG(ftag) AS avg_ag
           FROM historical_matches
           WHERE league_code = ? AND match_date < ?""",
        (league_code, before_date),
    ).fetchone()
    n = row["n"] or 0
    if n == 0:
        return {"n": 0, "avg_home_goals": 1.45, "avg_away_goals": 1.15, "home_adv": 1.26}
    avg_hg = float(row["avg_hg"])
    avg_ag = float(row["avg_ag"])
    return {
        "n": n,
        "avg_home_goals": round(avg_hg, 4),
        "avg_away_goals": round(avg_ag, 4),
        "home_adv": round(avg_hg / max(0.2, avg_ag), 4),
    }


def match_features(
    con,
    league_code: str,
    home_team: str,
    away_team: str,
    match_date: str,
    window: int = 5,
) -> dict:
    """Build a complete leak-free feature vector for an upcoming or historical match."""
    home = normalize_team(home_team, con)
    away = normalize_team(away_team, con)
    return {
        "league_code": league_code,
        "match_date": match_date,
        "home_team": home,
        "away_team": away,
        "baseline": league_baseline(con, league_code, match_date),
        "home_all": team_form(con, home, match_date, n=window, venue=None),
        "away_all": team_form(con, away, match_date, n=window, venue=None),
        "home_venue": team_form(con, home, match_date, n=window, venue="home"),
        "away_venue": team_form(con, away, match_date, n=window, venue="away"),
    }


# ---------------------------------------------------------------------------
# Sportradar GISMO live-stats overlay
# ---------------------------------------------------------------------------

def _sport_filter(sport_id: str | None) -> tuple[str, list]:
    if sport_id == "sr:sport:1":
        return " AND (sport_id = 'sr:sport:1' OR sport_id IS NULL)", []
    if sport_id:
        return " AND sport_id = ?", [sport_id]
    return "", []


_GENERIC_CLUB_WORDS = {
    "real", "city", "united", "athletic", "atletico", "sporting", "club", "inter",
    "nacional", "santa", "deportivo", "olympic", "olympique", "union", "dynamo",
    "dinamo", "racing", "royal", "stade", "saint", "santo", "young", "boys",
    "wanderers", "rovers", "albion", "town", "county", "rangers",
}


def _distinctive_tokens(name: str) -> list[str]:
    """Return lowercase alphanumeric tokens of length >= 4 that aren't generic club words."""
    toks = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", name or "") if len(w) >= 4]
    distinct = [w for w in toks if w not in _GENERIC_CLUB_WORDS]
    return distinct


def _lookup_team_row(con, table: str, team_name: str, sport_id: str | None = None, order_clause: str = ""):
    """Safely look up a team in `team_form_cache` or `league_standings` without generic-token collisions."""
    sf_sql, sf_args = _sport_filter(sport_id)
    canon = normalize_team(team_name, con, sport_id=sport_id)
    cleaned = " ".join(_STRIP_SUFFIX.sub("", team_name or "").split())
    candidates: list[str] = []
    for c in (team_name, canon, cleaned):
        if c and c not in candidates:
            candidates.append(c)

    for cand_name in candidates:
        row = con.execute(
            f"SELECT * FROM {table} WHERE lower(team_name) = lower(?){sf_sql}{order_clause} LIMIT 1",
            (cand_name, *sf_args),
        ).fetchone()
        if row:
            return row

    tokens = _distinctive_tokens(team_name) or _distinctive_tokens(canon)
    if not tokens:
        # Purely generic club words (e.g. "Real" or "City" alone): require full phrase containment
        phrase = (cleaned or team_name or "").strip().lower()
        if len(phrase) >= 5:
            return con.execute(
                f"SELECT * FROM {table} WHERE lower(team_name) LIKE ?{sf_sql}{order_clause} LIMIT 1",
                (f"%{phrase}%", *sf_args),
            ).fetchone()
        return None

    anchor = max(tokens, key=len)
    cands = con.execute(
        f"SELECT * FROM {table} WHERE lower(team_name) LIKE lower(?){sf_sql}{order_clause} LIMIT 25",
        (f"%{anchor}%", *sf_args),
    ).fetchall()
    scored_hits: list[tuple[int, int, object]] = []
    req_all = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", team_name or "") if len(w) >= 3]
    req_dist = set(tokens)
    for r in cands:
        cand_name_str = r["team_name"] or ""
        cand_toks = set(re.findall(r"[a-zA-Z0-9]+", cand_name_str.lower()))
        cand_dist = set(_distinctive_tokens(cand_name_str))
        req_in_cand = all(any(t == ct or (len(t) >= 5 and t in ct) for ct in cand_toks) for t in req_dist)
        cand_in_req = bool(cand_dist) and all(any(t == rt or (len(t) >= 5 and t in rt) for rt in req_all) for t in cand_dist)
        if not (req_in_cand or cand_in_req):
            continue
        overlap = sum(1 for w in req_all if any(w == ct or (len(w) >= 5 and w in ct) for ct in cand_toks))
        scored_hits.append((-overlap, abs(len(cand_name_str) - len(team_name)), r))
    if scored_hits:
        scored_hits.sort(key=lambda x: (x[0], x[1]))
        return scored_hits[0][2]
    return None


def sportradar_form(con, team_name: str, sport_id: str | None = None) -> dict:
    """Return cached Sportradar form-index data for `team_name` (fuzzy name match).

    Returns:
        {
            "found": bool,
            "team_id": int | None,
            "form_5": float | None,   # 5-match form index (1.0 = average)
            "form_3": float | None,
            "form_7": float | None,
            "recent_wdl": str,        # e.g. "WWDLW" (most recent last), "" if none
            "recent_matches": list,   # raw match list from cache
            "age_hours": float | None,
        }
    """
    empty = {
        "found": False, "team_id": None,
        "form_5": None, "form_3": None, "form_7": None,
        "recent_wdl": "", "recent_matches": [], "age_hours": None,
        "n_recent": 0, "avg_gf": None, "avg_ga": None,
        "home_avg_gf": None, "home_avg_ga": None, "home_n": 0,
        "away_avg_gf": None, "away_avg_ga": None, "away_n": 0,
        "o25_rate": None, "btts_rate": None, "cs_rate": None, "fts_rate": None,
        "last_match_date": None,
    }
    if not team_name:
        return empty
    try:
        import time, json as _json
        row = _lookup_team_row(con, "team_form_cache", team_name, sport_id=sport_id)
        if row is None:
            return empty
        age_h = (time.time() - row["fetched_at"]) / 3600.0
        matches = _json.loads(row["recent_json"]) if row["recent_json"] else []
        comp_matches = [m for m in matches if not m.get("is_friendly")]
        # Build WDL string from non-friendly matches, most recent last
        wdl = "".join(m.get("result", "") for m in comp_matches)[-7:]  # last 7 results
        recent_10 = comp_matches[-10:]
        scored = [m for m in recent_10 if m.get("gf") is not None and m.get("ga") is not None]
        home_m = [m for m in comp_matches if m.get("is_home") is True and m.get("gf") is not None and m.get("ga") is not None][-8:]
        away_m = [m for m in comp_matches if m.get("is_home") is False and m.get("gf") is not None and m.get("ga") is not None][-8:]
        n_s = len(scored)
        last_date = next((m.get("date_iso") for m in reversed(comp_matches) if m.get("date_iso")), None)
        return {
            "found": True,
            "team_id": row["team_id"],
            "form_5": row["form_5"],
            "form_3": row["form_3"],
            "form_7": row["form_7"],
            "recent_wdl": wdl,
            "recent_matches": matches[-5:],  # last 5 for display
            "age_hours": round(age_h, 1),
            "n_recent": n_s,
            "avg_gf": round(sum(float(m["gf"]) for m in scored) / n_s, 3) if n_s else None,
            "avg_ga": round(sum(float(m["ga"]) for m in scored) / n_s, 3) if n_s else None,
            "home_avg_gf": round(sum(float(m["gf"]) for m in home_m) / len(home_m), 3) if home_m else None,
            "home_avg_ga": round(sum(float(m["ga"]) for m in home_m) / len(home_m), 3) if home_m else None,
            "home_n": len(home_m),
            "away_avg_gf": round(sum(float(m["gf"]) for m in away_m) / len(away_m), 3) if away_m else None,
            "away_avg_ga": round(sum(float(m["ga"]) for m in away_m) / len(away_m), 3) if away_m else None,
            "away_n": len(away_m),
            "o25_rate": round(sum(1 for m in scored if float(m["gf"]) + float(m["ga"]) > 2) / n_s, 3) if n_s else None,
            "btts_rate": round(sum(1 for m in scored if float(m["gf"]) > 0 and float(m["ga"]) > 0) / n_s, 3) if n_s else None,
            "cs_rate": round(sum(1 for m in scored if float(m["ga"]) == 0) / n_s, 3) if n_s else None,
            "fts_rate": round(sum(1 for m in scored if float(m["gf"]) == 0) / n_s, 3) if n_s else None,
            "last_match_date": last_date,
            "tournaments": sorted({str(m.get("tournament") or "").strip() for m in scored if m.get("tournament")}),
        }
    except Exception:
        return empty


def league_standing_row(con, team_name: str, sport_id: str | None = None) -> dict | None:
    """Return full cached standing row (including home/away splits) for `team_name`, or None."""
    try:
        row = _lookup_team_row(con, "league_standings", team_name, sport_id=sport_id, order_clause=" ORDER BY fetched_at DESC")
        if row:
            return dict(row)
    except Exception:
        pass
    return None


def league_position(con, team_name: str, sport_id: str | None = None) -> int | None:
    """Return current league table position from league_standings cache, or None."""
    row = league_standing_row(con, team_name, sport_id=sport_id)
    return row["pos"] if row else None


def sportradar_usual_lineup(con, team_id: int | None = None, team_name: str = "", sport_id: str | None = None) -> dict | None:
    """Return cached Sportradar stats_team_usuallineup summary (formation, avg_minutes, XI market value)."""
    try:
        import json as _json
        row = None
        if team_id:
            row = con.execute(
                "SELECT * FROM team_lineup_cache WHERE team_id = ? ORDER BY fetched_at DESC LIMIT 1",
                (int(team_id),),
            ).fetchone()
        if row is None and team_name:
            row = _lookup_team_row(con, "team_lineup_cache", team_name, sport_id=sport_id, order_clause=" ORDER BY fetched_at DESC")
        if row is None:
            return None
        players = _json.loads(row["players_json"]) if row["players_json"] else []
        mv = row["total_market_value"]
        avg_m = row["avg_minutes"]
        return {
            "team_id": row["team_id"],
            "season_id": row["season_id"],
            "formation": row["formation"] or "",
            "n_starters": row["n_starters"] or len(players),
            "avg_minutes": round(float(avg_m), 1) if avg_m is not None else None,
            "total_market_value_m": round(float(mv) / 1_000_000.0, 2) if mv is not None else None,
            "players": players,
        }
    except Exception:
        return None


def sportradar_match_context(con, home_team: str, away_team: str, sport_id: str | None = None) -> dict:
    """Convenience wrapper: return Sportradar form + league position/splits for both teams.

    Returns:
        {
            "home": {form_5, form_3, form_7, recent_wdl, league_pos, standing, found, age_hours},
            "away": {same},
            "h2h_summary": {"home_wins": int, "draws": int, "away_wins": int, "total": int} | None,
        }
    """
    home_sr = sportradar_form(con, home_team, sport_id=sport_id)
    away_sr = sportradar_form(con, away_team, sport_id=sport_id)
    home_st = league_standing_row(con, home_team, sport_id=sport_id)
    away_st = league_standing_row(con, away_team, sport_id=sport_id)
    home_sr["league_pos"] = home_st["pos"] if home_st else None
    away_sr["league_pos"] = away_st["pos"] if away_st else None
    home_sr["standing"] = home_st
    away_sr["standing"] = away_st
    home_sr["usual_lineup"] = sportradar_usual_lineup(con, team_id=home_sr.get("team_id"), team_name=home_team, sport_id=sport_id)
    away_sr["usual_lineup"] = sportradar_usual_lineup(con, team_id=away_sr.get("team_id"), team_name=away_team, sport_id=sport_id)

    # H2H from cache
    h2h_summary = None
    h2h_rates = None
    try:
        import json as _json
        sf_sql, sf_args = _sport_filter(sport_id)
        hid = home_sr.get("team_id")
        aid = away_sr.get("team_id")
        row = None
        if hid and aid:
            for pair in (f"{hid}_{aid}", f"{aid}_{hid}"):
                row = con.execute(
                    f"SELECT matches_json FROM h2h_cache WHERE pair_key = ?{sf_sql}",
                    (pair, *sf_args),
                ).fetchone()
                if row:
                    break
        if row is None:
            # Fallback: match by distinctive team tokens inside cached H2H matches
            h_words = _distinctive_tokens(home_team) or [w.lower() for w in re.split(r"\W+", home_team) if len(w) >= 4]
            a_words = _distinctive_tokens(away_team) or [w.lower() for w in re.split(r"\W+", away_team) if len(w) >= 4]
            if h_words and a_words:
                for cand in con.execute(
                    f"SELECT matches_json FROM h2h_cache WHERE 1=1{sf_sql} ORDER BY fetched_at DESC",
                    sf_args,
                ).fetchall():
                    txt = (cand["matches_json"] or "").lower()
                    if all(w in txt for w in h_words) and all(w in txt for w in a_words):
                        row = cand
                        break
        if row:
            matches = _json.loads(row["matches_json"]) if row["matches_json"] else []
            hw = dw = aw = 0
            h_low = home_team.lower()
            a_low = away_team.lower()
            for m in matches:
                w = m.get("winner")
                if not w:
                    dw += 1
                    continue
                win_team = (m.get("home") if w == "home" else m.get("away") or "").lower()
                if any(tok in win_team for tok in h_low.split() if len(tok) >= 4) or h_low in win_team:
                    hw += 1
                elif any(tok in win_team for tok in a_low.split() if len(tok) >= 4) or a_low in win_team:
                    aw += 1
                else:
                    dw += 1
            h2h_summary = {"home_wins": hw, "draws": dw, "away_wins": aw, "total": len(matches)}
            h2h_scored = [m for m in matches if m.get("gf") is not None and m.get("ga") is not None]
            n_h2h_s = len(h2h_scored)
            if n_h2h_s:
                h2h_rates = {
                    "avg_goals": round(sum(float(m["gf"]) + float(m["ga"]) for m in h2h_scored) / n_h2h_s, 2),
                    "o25_rate": round(sum(1 for m in h2h_scored if float(m["gf"]) + float(m["ga"]) > 2) / n_h2h_s, 3),
                    "btts_rate": round(sum(1 for m in h2h_scored if float(m["gf"]) > 0 and float(m["ga"]) > 0) / n_h2h_s, 3),
                }
    except Exception:
        pass

    return {"home": home_sr, "away": away_sr, "h2h_summary": h2h_summary, "h2h_rates": h2h_rates}
