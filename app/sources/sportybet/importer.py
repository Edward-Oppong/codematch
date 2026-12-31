"""Import SportyBet responses the user downloaded or copied from their own browser.

Accepts one or several responses in one paste or file (the console snippets save several, one per line),
and HAR exports. Only the JSON responses are kept: anything around them (URLs, headers, cookies pasted by
mistake) is skipped without being read or stored, and in a HAR only the response bodies are looked at.

Also handles Sportradar GISMO responses (stats_team_lastx, stats_versus_recent,
stats_season_standings) which SportyBet's stats widget loads from lmt.fn.sportradar.com.
"""
import base64
import json
import re
import time
from collections import Counter

from ... import store
from ...analysis import basketball, markets
from .parse import ParseError, classify, directory_sport_id, final_score, parse_code, parse_hub, parse_outrights
from ...sources.sportradar import parser as sr_parser


def extract_all_json(text):
    """Every JSON object/array found in the text, in order. Text between them is ignored."""
    dec = json.JSONDecoder(strict=False)  # SportyBet text fields contain raw control characters
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i] in "{[":
            try:
                obj, end = dec.raw_decode(text, i)
                out.append(obj)
                i = end
                continue
            except ValueError:
                pass
        i += 1
    return out


def is_har(obj):
    return isinstance(obj, dict) and isinstance(obj.get("log"), dict) and isinstance(obj["log"].get("entries"), list)


def _har_bodies(obj):
    """Response bodies only. Request URLs, headers and cookies in the file are never looked at."""
    for ent in obj["log"]["entries"]:
        c = (ent.get("response") or {}).get("content") or {}
        text = c.get("text")
        if not text:
            continue
        if c.get("encoding") == "base64":
            try:
                text = base64.b64decode(text).decode("utf-8", errors="replace")
            except ValueError:
                continue
        yield text


def _store_team_form(con, parsed: dict):
    """Upsert parsed team_lastx result into team_form_cache."""
    con.execute(
        """INSERT OR REPLACE INTO team_form_cache
           (team_id, team_name, fetched_at, form_3, form_5, form_7, recent_json, sport_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (parsed["team_id"], parsed["team_name"], parsed["fetched_at"],
         parsed.get("form_3"), parsed.get("form_5"), parsed.get("form_7"),
         json.dumps(parsed.get("matches", [])), parsed.get("sport_id") or "sr:sport:1"),
    )
    con.commit()


def _store_usual_lineup(con, parsed: dict):
    """Upsert parsed stats_team_usuallineup into team_lineup_cache."""
    tid = parsed["team_id"]
    row = con.execute("SELECT team_name FROM team_form_cache WHERE team_id=? LIMIT 1", (tid,)).fetchone()
    team_name = row["team_name"] if row else ""
    con.execute(
        """INSERT OR REPLACE INTO team_lineup_cache
           (team_id, season_id, sport_id, team_name, formation, n_starters,
            avg_minutes, total_market_value, players_json, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            tid, parsed.get("season_id") or "", parsed.get("sport_id") or "sr:sport:1",
            team_name, parsed.get("formation") or "", parsed.get("n_starters") or 0,
            parsed.get("avg_minutes"), parsed.get("total_market_value"),
            json.dumps(parsed.get("players", [])), parsed["fetched_at"],
        ),
    )
    con.commit()


def _store_h2h(con, parsed: dict):
    """Upsert parsed h2h result into h2h_cache."""
    pair = f"{parsed['team1_id']}_{parsed['team2_id']}"
    con.execute(
        """INSERT OR REPLACE INTO h2h_cache
           (pair_key, team1_id, team2_id, fetched_at, matches_json, sport_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (pair, str(parsed["team1_id"]), str(parsed["team2_id"]),
         parsed["fetched_at"], json.dumps(parsed.get("matches", [])), parsed.get("sport_id") or "sr:sport:1"),
    )
    con.commit()


def _infer_standings_sport_id(con, tid: str) -> str:
    """Infer whether a season_id/tournament_id standings table belongs to football or basketball."""
    if not tid:
        return "sr:sport:1"
    for r in con.execute("SELECT body FROM blobs WHERE key LIKE 'sr_match:%'"):
        try:
            b = json.loads(r["body"])
            if str(b.get("season_id")) == str(tid) or str(b.get("tournament_id")) == str(tid):
                sid = b.get("sport_id")
                if sid:
                    return f"sr:sport:{int(sid)}"
        except Exception:
            continue
    row = con.execute("SELECT sport_id FROM events WHERE tournament_id=? LIMIT 1", (f"sr:tournament:{tid}",)).fetchone()
    return (row["sport_id"] if row and row["sport_id"] else "sr:sport:1")


def _store_standings(con, rows: list):
    """Upsert league standings rows."""
    sid_cache = {}
    for r in rows:
        tid = str(r["tournament_id"] or "")
        sid = r.get("sport_id") or sid_cache.setdefault(tid, _infer_standings_sport_id(con, tid))
        con.execute(
            """INSERT OR REPLACE INTO league_standings
               (tournament_id, team_name, pos, played, won, drawn, lost,
                gf, ga, gd, points,
                pos_home, pos_away, played_home, played_away,
                gf_home, ga_home, gf_away, ga_away, points_home, points_away,
                fetched_at, sport_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (r["tournament_id"], r["team_name"], r.get("pos"), r.get("played"),
             r.get("won"), r.get("drawn"), r.get("lost"),
             r.get("gf"), r.get("ga"), r.get("gd"), r.get("points"),
             r.get("pos_home"), r.get("pos_away"), r.get("played_home"), r.get("played_away"),
             r.get("gf_home"), r.get("ga_home"), r.get("gf_away"), r.get("ga_away"),
             r.get("points_home"), r.get("points_away"),
             r.get("fetched_at"), sid),
        )
    con.commit()


def _upsert_match_intel(con, match_id: int, col: str, val_json: str, fetched_at: int, ref_name: str | None = None):
    """Upsert a single JSON column into `match_intel_cache` without overwriting sibling columns."""
    row = con.execute("SELECT 1 FROM match_intel_cache WHERE match_id=? LIMIT 1", (int(match_id),)).fetchone()
    if row:
        if ref_name is not None:
            con.execute(
                f"UPDATE match_intel_cache SET {col}=?, referee_name=?, fetched_at=? WHERE match_id=?",
                (val_json, ref_name, fetched_at, int(match_id)),
            )
        else:
            con.execute(
                f"UPDATE match_intel_cache SET {col}=?, fetched_at=? WHERE match_id=?",
                (val_json, fetched_at, int(match_id)),
            )
    else:
        con.execute(
            f"INSERT INTO match_intel_cache(match_id, fetched_at, referee_name, {col}) VALUES(?, ?, ?, ?)",
            (int(match_id), fetched_at, ref_name or "", val_json),
        )
    con.commit()


def _outline(x, depth=4):
    """The shape of a response (keys and types, no values), so a format we do not read can be fixed."""
    if depth == 0:
        return type(x).__name__
    if isinstance(x, dict):
        return {k: _outline(v, depth - 1) for k, v in list(x.items())[:25]}
    if isinstance(x, list):
        return [_outline(x[0], depth - 1), f"... {len(x)} items"] if x else []
    return type(x).__name__


def _keep_sample(con, sr_kind, obj, why):
    """Keep one example of an answer we could not read, for Settings, Data health. No keys or personal data are in it."""
    try:
        head = json.dumps(obj, ensure_ascii=False)[:2500]
        store.put_blob(con, f"sr_sample:{sr_kind}", "meta", {"kind": sr_kind, "why": why, "shape": _outline(obj), "head": head,
                                                              "ts": int(time.time())})
    except Exception:
        pass


def nothing_to_read(obj, sr_kind):
    """Why a Sportradar answer holds no stats, or None when it should have been readable. An empty answer is the
    answer: a new season, a small league or a team Sportradar does not cover. It is not a parsing fault."""
    try:
        doc = (obj.get("doc") or [None])[0]
    except Exception:
        return None
    if not isinstance(doc, dict) or "data" not in doc and doc.get("event") != "exception":
        return None
    data = doc.get("data")
    if doc.get("event") == "exception":
        msg = data.get("message") if isinstance(data, dict) else None
        return f"Sportradar said: {msg or 'an error'}"
    if not data:
        return "an empty answer, so no games or players on record yet"
    if isinstance(data, dict):
        if sr_kind == "team_disciplinary" and not data.get("stats"):
            return "no season numbers for this team yet"
        if sr_kind == "team_scoringconceding" and not (set(data) - {"team", "_doc"}):
            return "no season numbers for this team yet"
        if sr_kind == "season_topgoals" and not data.get("players"):
            return "no scorers on record yet"
        if sr_kind == "standings" and not data.get("tables"):
            return "no table yet for this league"
    return None


def _handle_sportradar(con, obj: dict, sr_kind: str):
    """Handle a Sportradar GISMO response. Returns (kind_str, [(ok, message)])."""
    kind, msgs = _handle_sportradar_inner(con, obj, sr_kind)
    bad = [m for ok, m in msgs if not ok]
    if bad:
        why = nothing_to_read(obj, sr_kind)
        if why:                                  # Sportradar answered, but it has nothing for this team, season or match
            m = re.search(r"(?:stats_match_stats|match_info)/(\d+)", str(obj.get("queryUrl") or ""))
            if m:                                # so the game can say "Sportradar has no stats for this match"
                store.put_blob(con, f"sr_none:{m.group(1)}", "meta", {"why": why, "ts": int(time.time())})
            return kind, [(True, f"Sportradar had no data ({sr_kind}): {why}")]
        _keep_sample(con, sr_kind, obj, bad[0])
    return kind, msgs


def _sportybet_teams(con, match_id) -> tuple:
    """SportyBet's own numbers for a saved game's (home, away) teams, or (None, None)."""
    r = con.execute("SELECT json_extract(unpack(body), '$.homeTeamId') AS h, json_extract(unpack(body), '$.awayTeamId') AS a FROM events "
                    "WHERE event_id=?", (f"sr:match:{match_id}",)).fetchone()
    num = lambda v: int(m.group(1)) if (m := re.search(r"(\d+)$", str(v or ""))) else None
    return (num(r["h"]), num(r["a"])) if r else (None, None)


def _known_team(con, team_id) -> dict | None:
    """What a saved match answer calls this team: {names, sport}, or None when no match names it."""
    for r in con.execute("SELECT body FROM blobs WHERE key LIKE 'sr_match:%' AND (json_extract(body, '$.home.team_id')=? "
                         "OR json_extract(body, '$.away.team_id')=?) LIMIT 1", (team_id, team_id)):
        b = json.loads(r["body"])
        side = b["home"] if b["home"].get("team_id") == team_id else b["away"]
        return {"names": f"{side.get('name') or ''} {side.get('mediumname') or ''}", "sport": int(b.get("sport_id") or 1)}
    return None


def _wrong_team(con, parsed) -> str | None:
    """Why this form answer is not the team we asked for, or None. A wrong team's results are worse than none."""
    known = _known_team(con, parsed["team_id"])
    if not known:
        return None
    words = lambda s: set(re.findall(r"\w+", (s or "").lower()))
    if parsed.get("sport_id") != f"sr:sport:{known['sport']}" or not words(parsed["team_name"]) & words(known["names"]):
        return f"asked for {known['names'].strip()}, got {parsed['team_name']}"
    return None


def _save_match_teams(con, parsed) -> str | None:
    """Save which two teams and season a match is, the key to all its other stats. Returns why not, when the teams are the wrong ones."""
    for side, own in zip((parsed["home"], parsed["away"]), _sportybet_teams(con, parsed["match_id"])):
        if own and side["team_id"] != own:
            return f"Left out: Sportradar's {side['name']} is not the team SportyBet lists for this game"
    store.put_blob(con, f"sr_match:{parsed['match_id']}", "meta", parsed,
                   name=f"{parsed['home']['mediumname']} v {parsed['away']['mediumname']}")
    sid_str = f"sr:sport:{int(parsed.get('sport_id') or 1)}"
    for side in (parsed["home"], parsed["away"]):
        if side["mediumname"] and side["name"] and side["mediumname"].lower() != side["name"].lower():
            con.execute(
                "INSERT OR IGNORE INTO team_aliases_sport(alias, sport_id, canonical_name) VALUES(?, ?, ?)",
                (side["mediumname"], sid_str, side["name"]),
            )
            if sid_str == "sr:sport:1":
                con.execute(
                    "INSERT OR IGNORE INTO team_aliases(alias, canonical_name) VALUES(?, ?)",
                    (side["mediumname"], side["name"]),
                )
    con.commit()
    return None


def _handle_sportradar_inner(con, obj: dict, sr_kind: str):
    try:
        if sr_kind == "match_stats":
            parsed = sr_parser.parse_match_stats(obj)
            if not parsed:
                return "sportradar_match_stats", [(False, "Could not parse Sportradar stats_match_stats response")]
            wrong = _save_match_teams(con, parsed)
            if wrong:
                return "sportradar_match_stats", [(False, wrong)]
            return "sportradar_match_stats", [(True, f"Sportradar match stats: {parsed['home']['mediumname']} vs {parsed['away']['mediumname']}")]
        if sr_kind == "usual_lineup":
            parsed = sr_parser.parse_usual_lineup(obj)
            if not parsed:
                return "sportradar_lineup", [(False, "Could not parse Sportradar stats_team_usuallineup response")]
            _store_usual_lineup(con, parsed)
            fm = f" ({parsed['formation']})" if parsed.get("formation") else ""
            return "sportradar_lineup", [(True, f"Sportradar usual lineup: team {parsed['team_id']}{fm} — {parsed['n_starters']} starters saved")]
        if sr_kind == "team_lastx":
            parsed = sr_parser.parse_team_lastx(obj)
            if not parsed:
                return "sportradar_stats", [(False, "Could not parse Sportradar stats_team_lastx response")]
            wrong = _wrong_team(con, parsed)
            if wrong:
                return "sportradar_stats", [(False, f"Left out the wrong team's results: {wrong}")]
            _store_team_form(con, parsed)
            n = len(parsed.get("matches", []))
            fi = parsed.get("form_5")
            fi_str = f" (5-match form index: {fi:.3f})" if fi is not None else ""
            return "sportradar_stats", [(True, f"Sportradar stats: {parsed['team_name']} — {n} recent matches{fi_str}")]
        if sr_kind == "h2h":
            parsed = sr_parser.parse_h2h(obj)
            if not parsed:
                return "sportradar_h2h", [(False, "Could not parse Sportradar h2h response")]
            _store_h2h(con, parsed)
            n = len(parsed.get("matches", []))
            return "sportradar_h2h", [(True, f"Sportradar H2H: {n} head-to-head matches saved")]
        if sr_kind == "standings":
            rows = sr_parser.parse_standings(obj)
            if not rows:
                return "sportradar_standings", [(False, "Could not parse Sportradar standings response")]
            _store_standings(con, rows)
            return "sportradar_standings", [(True, f"Sportradar standings: {len(rows)} teams saved")]
        if sr_kind == "season_uniqueteamstats":
            parsed = sr_parser.parse_season_uniqueteamstats(obj)
            if not parsed:
                return "sportradar_season_stats", [(False, "Could not parse Sportradar stats_season_uniqueteamstats")]
            for t in parsed["teams"]:
                con.execute(
                    """INSERT OR REPLACE INTO season_team_stats
                       (season_id, team_id, team_name, sport_id, fetched_at, stats_json)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (parsed["season_id"], t["team_id"], t["team_name"], parsed["sport_id"], parsed["fetched_at"], json.dumps(t)),
                )
            con.commit()
            return "sportradar_season_stats", [(True, f"Sportradar season team stats: {len(parsed['teams'])} teams saved (corners, cards, shots)")]
        if sr_kind == "season_overunder":
            parsed = sr_parser.parse_season_overunder(obj)
            if not parsed:
                return "sportradar_overunder", [(False, "Could not parse Sportradar stats_season_overunder")]
            for tid, u in parsed["teams"].items():
                con.execute(
                    "INSERT OR REPLACE INTO season_overunder_cache(season_id, team_id, fetched_at, ou_json) VALUES (?, ?, ?, ?)",
                    (parsed["season_id"], int(tid), parsed["fetched_at"], json.dumps(u)),
                )
            con.commit()
            return "sportradar_overunder", [(True, f"Sportradar season O/U splits: {len(parsed['teams'])} teams saved")]
        if sr_kind == "season_fixtures":
            parsed = sr_parser.parse_season_fixtures(obj)
            if not parsed:
                return "sportradar_results", [(False, "Could not parse Sportradar stats_season_fixtures")]
            from ...analysis import strength
            n = strength.save(con, parsed["season_id"], parsed["matches"], parsed["sport_id"] == "sr:sport:2")
            from ...analysis import goal_log
            goal_log.save(con, parsed)
            con.commit()
            return "sportradar_results", [(True, f"Sportradar season results: {len(parsed['matches'])} games, strength of {n} teams saved")]
        if sr_kind == "season_topgoals":
            parsed = sr_parser.parse_season_topgoals(obj)
            if not parsed:
                return "sportradar_topgoals", [(False, "Could not parse Sportradar stats_season_topgoals")]
            con.execute(
                "INSERT OR REPLACE INTO season_topscorers(season_id, fetched_at, players_json) VALUES (?, ?, ?)",
                (parsed["season_id"], parsed["fetched_at"], json.dumps(parsed["by_team"])),
            )
            con.commit()
            return "sportradar_topgoals", [(True, f"Sportradar top scorers: season {parsed['season_id']} ({len(parsed['by_team'])} teams) saved")]
        if sr_kind == "team_disciplinary":
            parsed = sr_parser.parse_team_disciplinary(obj)
            if not parsed:
                return "sportradar_discipline", [(False, "Could not parse Sportradar stats_season_teamdisciplinary")]
            con.execute(
                "INSERT OR REPLACE INTO team_discipline_scoring(team_id, season_id, kind, fetched_at, data_json) VALUES (?, ?, 'discipline', ?, ?)",
                (parsed["team_id"], parsed["season_id"], parsed["fetched_at"], json.dumps(parsed["stats"])),
            )
            con.commit()
            return "sportradar_discipline", [(True, f"Sportradar discipline stats: team {parsed['team_id']} saved")]
        if sr_kind == "team_scoringconceding":
            parsed = sr_parser.parse_team_scoringconceding(obj)
            if not parsed:
                return "sportradar_scoring", [(False, "Could not parse Sportradar stats_season_teamscoringconceding")]
            con.execute(
                "INSERT OR REPLACE INTO team_discipline_scoring(team_id, season_id, kind, fetched_at, data_json) VALUES (?, ?, 'scoring_conceding', ?, ?)",
                (parsed["team_id"], parsed["season_id"], parsed["fetched_at"], json.dumps(parsed["stats"])),
            )
            con.commit()
            return "sportradar_scoring", [(True, f"Sportradar scoring/conceding profile: team {parsed['team_id']} saved")]
        if sr_kind == "match_info":
            parsed = sr_parser.parse_match_info(obj)
            if not parsed:
                return "sportradar_match_info", [(False, "Could not parse Sportradar match_info")]
            teams = sr_parser.parse_match_stats(obj)              # match_info names both teams and the season too
            if teams:
                wrong = _save_match_teams(con, {**teams, "covers": sr_parser.covers(obj)})
                if wrong:
                    return "sportradar_match_info", [(False, wrong)]
            ref_name = (parsed.get("referee") or {}).get("name") or ""
            _upsert_match_intel(con, parsed["match_id"], "info_json", json.dumps(parsed), parsed["fetched_at"], ref_name=ref_name)
            return "sportradar_match_info", [(True, f"Sportradar match info: match {parsed['match_id']}" + (f" (ref: {ref_name})" if ref_name else ""))]
        if sr_kind == "match_funfacts":
            parsed = sr_parser.parse_match_funfacts(obj)
            if not parsed:
                return "sportradar_funfacts", [(False, "Could not parse Sportradar match_funfacts")]
            _upsert_match_intel(con, parsed["match_id"], "funfacts_json", json.dumps(parsed["facts"]), parsed["fetched_at"])
            return "sportradar_funfacts", [(True, f"Sportradar fun facts: {len(parsed['facts'])} insights saved")]
        if sr_kind == "match_squads":
            parsed = sr_parser.parse_match_squads(obj)
            if not parsed:
                return "sportradar_squads", [(False, "Could not parse Sportradar match_squads")]
            _upsert_match_intel(con, parsed["match_id"], "squads_json", json.dumps(parsed), parsed["fetched_at"])
            return "sportradar_squads", [(True, f"Sportradar squads: match {parsed['match_id']} ({len(parsed['home_starters'])}+{len(parsed['away_starters'])} starters) saved")]
        if sr_kind == "match_detailsextended":
            parsed = sr_parser.parse_match_detailsextended(obj)
            if not parsed:
                return "sportradar_live", [(False, "Could not parse Sportradar match_detailsextended")]
            _upsert_match_intel(con, parsed["match_id"], "live_json", json.dumps(parsed), parsed["fetched_at"])
            return "sportradar_live", [(True, f"Sportradar live stats: match {parsed['match_id']} saved")]
        if sr_kind == "match_timeline":
            parsed = sr_parser.parse_match_timeline(obj)
            if not parsed:
                return "sportradar_timeline", [(False, "Could not parse Sportradar match_timeline")]
            _upsert_match_intel(con, parsed["match_id"], "timeline_json", json.dumps(parsed), parsed["fetched_at"])
            return "sportradar_timeline", [(True, f"Sportradar live timeline: {len(parsed['events'])} events saved")]
        if sr_kind == "match_situation":
            parsed = sr_parser.parse_match_situation(obj)
            if not parsed:
                return "sportradar_situation", [(False, "Could not parse Sportradar stats_match_situation")]
            _upsert_match_intel(con, parsed["match_id"], "situation_json", json.dumps(parsed), parsed["fetched_at"])
            return "sportradar_situation", [(True, f"Sportradar match momentum: match {parsed['match_id']} saved")]
    except Exception as e:
        return f"sportradar_{sr_kind}", [(False, f"Sportradar import error ({sr_kind}): {type(e).__name__}: {e}")]
    return f"sportradar_{sr_kind}", [(False, f"Unknown Sportradar kind: {sr_kind}")]


def _handle(con, obj):
    """Import one parsed response. Returns (kind, [(ok, message), ...])."""
    # --- Sportradar GISMO stats (stats_team_lastx, h2h, standings) ---
    sr_kind = sr_parser.classify(obj)
    if sr_kind:
        return _handle_sportradar(con, obj, sr_kind)

    kind = classify(obj)
    msgs = []
    try:
        if kind == "code" and not (obj["data"].get("ticket") and obj["data"].get("outcomes")):
            code = obj["data"]["shareCode"].upper()
            store.put_blob(con, "last_made_code", "meta", {"code": code})
            msgs.append((True, f"Booking code {code} made on SportyBet. Fetch it on Codes to review it."))
        elif kind == "code":
            code = obj["data"]["shareCode"].upper()
            sels = parse_code(obj)
            store.save_code(con, code, sels)
            for o in obj["data"].get("outcomes") or []:             # a code whose games are over can bring their scores along
                if final_score(o):
                    from .parse import detailed_score
                    store.save_result(con, o["eventId"], *final_score(o), periods=detailed_score(o))
            msgs.append((True, f"Booking code {code}: saved {len(sels)} selections"))
        elif kind == "hub":
            names = store.league_names(con)
            have = {c["code"] for c in store.codes(con)}
            got, skipped = parse_hub(obj, lambda tid: names.get(tid) or tid or "league not known")
            for c in got:
                store.save_code(con, c["code"], c["sels"], source="hub", popularity=c["popularity"], commit=False)
            con.commit()
            new = sum(1 for c in got if c["code"] not in have)
            msgs.append((True, f"Code Hub: saved {len(got)} codes ({new} new)" + (
                f"; left out {skipped} that aren't accumulators (system or other bet types)" if skipped else "")))
        elif kind == "event":
            ev = obj["data"]
            score, live = final_score(ev), None
            if score:
                from .parse import detailed_score
                store.save_result(con, ev["eventId"], *score, periods=detailed_score(ev))
                if not con.execute("SELECT 1 FROM events WHERE event_id=?", (ev["eventId"],)).fetchone():       # so a checked match has its name
                    store.put_blob(con, f'match_name:{ev["eventId"]}', "meta", {"match": f'{ev.get("homeTeamName")} v {ev.get("awayTeamName")}', "start_ms": ev.get("estimateStartTime")})
                msgs.append((True, f'{ev.get("homeTeamName")} v {ev.get("awayTeamName")}: final score '
                                   f'{score[0] + score[2]}:{score[1] + score[3]} saved (half time {score[0]}:{score[1]})'))
            else:
                from ...analysis import course
                live = course.now(ev)
                if live:
                    store.put_blob(con, f'live:{ev["eventId"]}', "meta", live)
                    con.commit()
                    msgs.append((True, f'{ev.get("homeTeamName")} v {ev.get("awayTeamName")}: {live["score"]} now'))
            if ev.get("markets") or not (score or live):
                msgs.append((True, store.save_event(con, ev, full=True)))
        elif kind == "league":
            for lg in obj["data"]:                      # one response can hold several leagues
                if not isinstance(lg, dict) or "events" not in lg:
                    continue
                evs = lg.get("events") or []
                sid = lg.get("sportId") or ((evs[0].get("sport") or {}).get("id") if evs else None) or "sr:sport:1"
                league = {"id": lg["id"], "name": lg.get("name", lg["id"]), "category": lg.get("categoryName"),
                          "sport_id": sid}
                results = [(e, store.save_event(con, e, league=league, commit=False)) for e in evs]
                con.commit()
                left = [r for _e, r in results if r.startswith(store.LEFT_OUT)]
                evs = [e for e, r in results if not r.startswith(store.LEFT_OUT)]
                store.put_blob(con, f"league:{lg['id']}", "league", {**league, "eventIds": [e["eventId"] for e in evs]},
                               n=len(evs), name=league["name"])
                skipped = (f"; left out {len(left)} without odds or a kick-off time ("
                           + ", ".join(r[len(store.LEFT_OUT) + 1:].split(":")[0] for r in left[:3])
                           + ("..." if len(left) > 3 else "") + ")") if left else ""
                if sid == "sr:sport:2":
                    msgs.append((True, f"Basketball league {league['name']}: saved {len(evs)} games{skipped}"))
                else:
                    fams = [markets.families_present(e) for e in evs]
                    nb, nc = sum(f["bookings"] for f in fams), sum(f["corners"] for f in fams)
                    extra = (f" ({nb} with bookings, {nc} with corners)" if nb or nc else
                             " with their main odds only (no bookings or corners in this response)")
                    msgs.append((True, f"League {league['name']}: saved {len(evs)} games{extra}{skipped}"))
        elif kind == "calendar":
            from ... import fixtures
            _, n, _ = fixtures.save_page(con, obj)
            msgs.append((True, f"Calendar: {n} games listed"))
        elif kind == "directory":
            ids = lambda d: {t["id"] for c in d["data"]["sportList"][0]["categories"] for t in c.get("tournaments", [])}
            sid = directory_sport_id(obj)
            dir_key = "directory" if sid == "sr:sport:1" else f"directory:{sid}"
            new_key = "directory_new" if sid == "sr:sport:1" else f"directory_new:{sid}"
            label_pfx = "Basketball league" if sid == "sr:sport:2" else "League"
            old, _ = store.directory(con, sport_id=sid)
            now = ids(obj)
            store.put_blob(con, dir_key, "directory", obj, name=f"{label_pfx} directory")
            n = len(now)
            if old:
                try:
                    added = sorted(now - ids(old))
                except (KeyError, IndexError, TypeError):
                    added = []
                store.put_blob(con, new_key, "meta", added, n=len(added))
                msgs.append((True, f"{label_pfx} list refreshed: {n} leagues" + (
                    f", {len(added)} new since the last refresh" if added else ", none new since the last refresh")))
            else:
                msgs.append((True, f"{label_pfx} directory saved ({n} leagues)"))
        elif kind == "outrights":
            parsed = parse_outrights(obj)
            sid = parsed["sport_id"]
            tours = parsed["tournaments"]
            store.put_blob(con, f"outrights:{sid}", "outrights", parsed, n=len(tours),
                           name=f"Season tournaments ({sid})")
            preview = ", ".join(t["name"] for t in tours[:4]) + ("..." if len(tours) > 4 else "")
            lbl = "Basketball outrights" if sid == "sr:sport:2" else "Outrights"
            msgs.append((True, f"{lbl}: saved {len(tours)} tournaments" + (f" ({preview})" if preview else "")))
        elif kind == "banned":
            store.put_blob(con, "banned", "banned", obj["data"], n=len(obj["data"]), name="Blocked matches")
            msgs.append((True, f"Blocked-match list saved ({len(obj['data'])} ids); those games will be hidden"))
    except (KeyError, ValueError, TypeError, IndexError) as e:
        why = str(e) if isinstance(e, ParseError) else f"{type(e).__name__}: {e}"
        msgs.append((False, f"Could not read a {kind or 'unknown'} response: {why}"))
    return kind, msgs


def _import_har(con, obj):
    kinds, bad, scanned = Counter(), [], 0
    for text in _har_bodies(obj):
        scanned += 1
        if text.lstrip()[:1] not in ("{", "["):
            continue
        for doc in extract_all_json(text):
            kind, msgs = _handle(con, doc)
            if kind:
                kinds[kind] += sum(1 for ok, _ in msgs if ok)
            bad += [m for ok, m in msgs if not ok]
    names = {"event": "games", "league": "leagues", "code": "booking codes", "hub": "Code Hub lists", "directory": "league directories",
             "outrights": "outright tournaments", "banned": "blocked lists"}
    got = ", ".join(f"{n} {names[k]}" for k, n in kinds.items() if n)
    out = [(True, f"HAR file: read {scanned} responses and imported {got}.")] if got else \
          [(False, f"HAR file: read {scanned} responses but none were game, league or booking-code data.")]
    return out + [(False, m) for m in bad[:5]]


def import_text(con, text):
    """Returns a list of (ok, message)."""
    docs = extract_all_json(text)
    if not docs:
        return [(False, "No JSON found. The file or paste should contain a SportyBet response (it starts with { or [).")]
    msgs = []
    need_naming = False
    for obj in docs:
        if is_har(obj):
            msgs += _import_har(con, obj)
            need_naming = True
            continue
        kind, m = _handle(con, obj)
        if kind in ("league", "directory", "hub", "outrights"):
            need_naming = True
        if not m and isinstance(obj, dict) and obj.get("bizCode") not in (None, 10000):
            m = [(False, f"SportyBet said: {obj.get('message') or 'error ' + str(obj.get('bizCode'))}")]
        msgs += m or [(False, "A JSON block was found but it isn't a response type the app uses "
                              "(booking code, Code Hub list, game, league, league directory).")]
    if need_naming:
        store.name_leagues(con)
    return msgs
