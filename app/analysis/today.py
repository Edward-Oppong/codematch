"""One suggestion per game for the Today and Build pages, chosen the same way on both."""
import time

from . import calibrate, features, gate, reasoning, settle
from .. import store

MODES = {"safe": "Safer", "pays": "Pays more"}
TIE = 0.03      # scores closer than this are treated as equal, and the chosen mode decides
# "Safer" must hold on both numbers: SportyBet's own chance and the engine's adjusted one (the lower of the two).
_BAND = {"safe": lambda c: min(c["prob"], c.get("adjusted") if c.get("adjusted") is not None else c["prob"]) >= 0.70
         and c["odds"] >= 1.15,
         "pays": lambda c: 0.35 <= c["prob"] < 0.70 and 1.60 <= c["odds"] <= 4.0}
_PREFER = {"safe": lambda c: (c["prob"], c["score"]), "pays": lambda c: (c["odds"], c["score"])}


def choose(candidates, mode):
    """The best candidate for this mode, or None. Highest score wins; near ties go to the safer pick in 'safe'
    mode and the higher odds in 'pays' mode."""
    band = [c for c in candidates if _BAND[mode](c)]
    if not band:
        return None
    top = max(c["score"] for c in band)
    return max((c for c in band if c["score"] >= top - TIE), key=_PREFER[mode])


def shortlist(candidates, mode, k=4, slack=0.10):
    """The picks still in the running for one game: those in the mode's band whose score is within {slack} of the best,
    best first. This is what the judge chooses between, so it can never pick something the rules had already ruled out."""
    band = [c for c in candidates if _BAND[mode](c)]
    if not band:
        return []
    top = max(c["score"] for c in band)
    near = [c for c in band if c["score"] >= top - slack]
    first = choose(candidates, mode)
    near.sort(key=lambda c: (c is not first,) + tuple(-x for x in _PREFER[mode](c)))
    return near[:k]


def games_with_candidates(con, sport, start_ms, end_ms, cal_adj=None, limit=80):
    """[(game row, [candidate, ...])] for games that haven't started. Picks the engine marks AVOID or CAUTION are
    left out. 'prob' is SportyBet's own chance; the engine's adjusted figure is kept as 'adjusted'."""
    is_bb = sport == "bb"
    sport_id = "sr:sport:2" if is_bb else "sr:sport:1"
    imported = {l["tournament_id"] for l in store.imported_leagues(con, sport_id=sport_id)}
    games = store.list_events(con, start_ms, end_ms, sorted(imported) or None, sport_id=sport_id)
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games])
    games = reasoning.dedupe_by_game([g for g in games if g["event_id"] not in blocked])[:limit]
    ids = [g["event_id"] for g in games]
    # only picks a final score can settle, so the track record covers everything suggested
    families = ["lines", "totals"] if is_bb else ["goals"]
    priced = store.load_picks(con, ids, families) if ids else {}
    steam = store.steam_map(con, ids)
    consensus = store.consensus_counts(con, ids)
    out = []
    need_stats = store.settings(con).get("need_stats", True) is not False
    for g in games:
        eid = g["event_id"]
        sr = features.sportradar_match_context(con, g["home"], g["away"], sport_id=sport_id, event_id=eid)
        # odds age is left out here: the page shows it once, rather than marking every pick CAUTION
        mr = reasoning.reason_match(
            priced.get(eid) or {}, sr_ctx=sr, start_ms=g.get("start_ms"), sport_id=sport_id,
            steam_map={lbl: v for (e, lbl), v in steam.items() if e == eid},
            consensus_map={p: n for (e, _m, p), n in consensus.items() if e == eid},
            cal_adj=cal_adj, event_id=eid, tournament=g.get("tournament"))
        cands, held = [], {}
        now = int(time.time() * 1000)
        ai_only = False
        if need_stats and not any(r.get("basis") == "prices and stats" for r in mr["by_label"].values()):
            if not ai_allowed(con, eid):
                out.append(({**g, "held": {}, "waiting_stats": True}, []))   # no stats, so no decision yet
                continue
            ai_only = True                      # the person let the AI look this game up online instead
        for label, v in (priced.get(eid) or {}).items():
            r = mr["by_label"].get(label)
            if not r or v.get("cond"):
                continue
            readable = is_bb or reasoning._mask_obj(label, v) is not None
            why = gate.check({"odds": v.get("odds"), "prob": v.get("prob"), "push": v.get("push_prob"),
                              "start_ms": g.get("start_ms")}, now,
                             v.get("mkt_at") or g.get("saved_at"), r["verdict"], readable)
            if why:
                held[why] = held.get(why, 0) + 1
                continue
            cands.append({
                "event_id": eid, "match": f'{g["home"]} v {g["away"]}', "home": g["home"], "away": g["away"],
                "start_ms": g.get("start_ms"), "label": label, "odds": v["odds"], "prob": v["prob"],
                "push": v.get("push_prob") or 0, "mid": v.get("mid"), "spec": v.get("spec") or "",
                "odesc": v.get("odesc") or "", "adjusted": r["reasoned_prob"], "score": r["reasoned_score"],
                "verdict": r["verdict"], "pros": r["pros"], "cons": r["cons"], "basis": r.get("basis"),
                "move": steam.get((eid, label)),
                "sel": {"eventId": eid, "marketId": v.get("mid"), "specifier": v.get("spec") or "",
                        "outcomeId": v.get("oid")}})
        out.append(({**g, "held": held, "ai_only": ai_only}, cands))
    return out


def _ago(hours):
    """'12 min', '5 h' or '9 days' for an age in hours."""
    if hours < 1:
        return f"{max(1, int(hours * 60))} min"
    if hours < 48:
        return f"{int(hours)} h"
    return f"{int(hours // 24)} days"


def stats_state(con, g):
    """Where one game stands with stats: ('found' | 'old' | 'none' | 'asked' | 'not asked', words for the page).
    found: both teams have saved form that is not too old (the words say how old). old: it is older than the
    Settings limit, so it is ignored until fetched again. none: Sportradar said it has no such match. asked: the
    stats were requested but nothing came back to save. Teams are found by the match id when its answer is saved,
    by name otherwise."""
    h_id, a_id = features.match_team_ids(con, g.get("event_id"))
    rows = [features.form_row(con, g.get("home") or "", h_id), features.form_row(con, g.get("away") or "", a_id)]
    if all(rows):
        oldest = max((time.time() - (r["fetched_at"] or 0)) / 3600.0 for r in rows)
        if oldest > features.stats_max_age_h(con):
            return "old", f"stats are {_ago(oldest)} old, so they are ignored until fetched again"
        return "found", f"stats saved, fetched {_ago(oldest)} ago"
    mid = str(g.get("event_id") or "").split(":")[-1]
    if store.get_blob(con, f"sr_none:{mid}"):
        return "none", "Sportradar has no stats for this match"
    if store.get_blob(con, f"sr_asked:{mid}"):
        return "asked", "asked, nothing came back to save"
    return "not asked", "stats not asked for yet"


def ai_allowed(con, event_id):
    """True when the person chose to let the AI look this game up online, because Sportradar has no stats for it."""
    return bool(store.get_blob(con, f"ai_ok:{str(event_id).split(':')[-1]}"))


def needs_stats(con):
    return store.settings(con).get("need_stats", True) is not False


def split_by_stats(con, rows):
    """(rows whose game has stats, names of games still waiting for stats). With the 'only pick games that have
    stats' rule off, every row is ready. Rows carry the engine's reading in r['reason']."""
    if not needs_stats(con):
        return rows, []
    ready, waiting = [], {}
    for r in rows:
        if (r.get("reason") or {}).get("basis") == "prices and stats":
            ready.append(r)
        else:
            waiting.setdefault(r["event_id"], r.get("match") or f'{r.get("home", "")} v {r.get("away", "")}')
    return ready, list(waiting.values())


def settled_calibration(con):
    """Return {canonical_family: edge_fraction} from settled code legs, if enough history exists."""
    codes = [c["code"] for c in store.codes(con)]
    if not codes:
        return {}
    res, manual = store.results(con), store.manual_results(con)
    if not res and not manual:
        return {}
    all_legs = store.load_all_legs(con)
    settled_legs = []
    for c in codes:
        legs = all_legs.get(c, [])
        if legs:
            s = settle.settle_code(legs, res, manual, c)
            settled_legs.extend(l for l in s["legs"] if l.get("status") in ("won", "lost"))
    return calibrate.calibration_adjustments(settled_legs) if settled_legs else {}
