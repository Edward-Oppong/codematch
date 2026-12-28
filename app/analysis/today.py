"""One suggestion per game for the Today and Build pages, chosen the same way on both."""
import time

from . import calibrate, features, gate, price, reasoning, settle
from .. import store

STRONG = True     # the strong pick rules below. Older tests that check one layer alone switch them off.
MODES = {"safe": "Highest chance", "value": "Best value", "pays": "Pays more"}
BIG_EDGE = 0.08  # an edge above this is more often our own mistake than SportyBet's, so more than this earns no extra rank


def _ev(c):
    """Expected profit per 1 staked on our estimate."""
    return (c.get("adjusted") or 0) * c["odds"] + (c.get("push") or 0) - 1.0


TIE = 0.03      # scores closer than this are treated as equal, and the chosen mode decides
# "Safer" must hold on both numbers: SportyBet's own chance and the engine's adjusted one (the lower of the two).
_BAND = {"safe": lambda c: min(c["prob"], c.get("adjusted") if c.get("adjusted") is not None else c["prob"]) >= 0.70
         and c["odds"] >= 1.15,
         "pays": lambda c: 0.35 <= c["prob"] < 0.70 and 1.60 <= c["odds"] <= 4.0,
         # the price beats our estimate by more than our own possible error, with team stats behind it (see reason_pick)
         "value": lambda c: (c.get("kelly") or 0) > 0 and c["odds"] <= 5.0}
_PREFER = {"safe": lambda c: (c["prob"], c["score"]), "pays": lambda c: (c["odds"], c["score"]),
           "value": lambda c: (min(_ev(c), BIG_EDGE), c["prob"])}


def choose(candidates, mode):
    """The best candidate for this mode, or None. Highest score wins; near ties go to the safer pick in 'safe'
    mode and the higher odds in 'pays' mode."""
    band = [c for c in candidates if _BAND[mode](c)]
    if not band:
        return None
    if mode == "value":                 # the edge decides here, not the general score; among big ones, the likelier pick
        return max(band, key=_PREFER[mode])
    top = max(c["score"] for c in band)
    return max((c for c in band if c["score"] >= top - TIE), key=_PREFER[mode])


def shortlist(candidates, mode, k=4, slack=0.10):
    """The picks still in the running for one game: those in the mode's band whose score is within {slack} of the best,
    best first. This is what the judge chooses between, so it can never pick something the rules had already ruled out."""
    band = [c for c in candidates if _BAND[mode](c)]
    if not band:
        return []
    top = max(c["score"] for c in band)
    near = band if mode == "value" else [c for c in band if c["score"] >= top - slack]
    first = choose(candidates, mode)
    near.sort(key=lambda c: (c is not first,) + tuple(-x for x in _PREFER[mode](c)))
    return near[:k]


def one_of_each_bet(cands):
    """SportyBet sells the same bet under several names, often at different odds. Keep the best price
    of each, so the pick is never the worse priced copy and the supervisors are never asked to choose between copies.
    Two picks are the same bet when they win and push on exactly the same scores."""
    best = {}
    for c in cands:
        bet = c.pop("_bet", None)
        key = bet if bet is not None else ("label", c["label"])
        if key not in best or c["odds"] > best[key]["odds"]:
            best[key] = c
    return list(best.values())


def games_with_candidates(con, sport, start_ms, end_ms, cal_adj=None, limit=80, families=None, tids=None, max_cost=price.SYSTEM_LIMIT):
    """[(game row, [candidate, ...])] for games that haven't started. Picks the engine marks AVOID or CAUTION are
    left out. 'prob' is SportyBet's own chance; the engine's adjusted figure is kept as 'adjusted'.

    The strong pick rules (STRONG): the game passed the price check, every market of it is in, its stats are in, the option costs at most max_cost per 100 staked, and the season stats do not point against it.
    Fitting the filters is checked in choice.py; news and the final yes belong to the supervisors."""
    is_bb = sport == "bb"
    sport_id = "sr:sport:2" if is_bb else "sr:sport:1"
    imported = {l["tournament_id"] for l in store.imported_leagues(con, sport_id=sport_id)}
    wanted = (imported & set(tids)) if tids else imported
    games = store.list_events(con, start_ms, end_ms, sorted(wanted or imported) or None, sport_id=sport_id)
    blocked = store.banned_ids(con) | store.ensure_picks(con, [g["event_id"] for g in games])
    out = []
    games = reasoning.dedupe_by_game([g for g in games if g["event_id"] not in blocked])
    if STRONG:
        fair = price.fair_games(con)
        full = {r["event_id"] for r in con.execute("SELECT event_id FROM events WHERE full_at IS NOT NULL")}
        games = [g for g in games if g["event_id"] in full and g["event_id"].split(":")[-1] in fair]
        cheap = lambda g: fair[g["event_id"].split(":")[-1]]["cost"] <= max_cost + 1     # 1 spare: the odds may have been refreshed since
        out = [({**g, "held": {}, "refused": [], "dear": 1}, []) for g in games if not cheap(g)]      # checked: no option can be cheap enough
        games = [g for g in games if cheap(g)]
    games = games[:limit]
    ids = [g["event_id"] for g in games]
    # only picks a final score can settle, so the track record covers everything suggested
    families = families or (["lines", "totals"] if is_bb else ["goals"])
    priced = store.load_picks(con, ids, families) if ids else {}
    steam = store.steam_map(con, ids)
    consensus = store.consensus_counts(con, ids)
    need_stats = needs_stats(con)
    for g in games:
        eid = g["event_id"]
        sr = features.sportradar_match_context(con, g["home"], g["away"], sport_id=sport_id, event_id=eid)
        # odds age is left out here: the page shows it once, rather than marking every pick CAUTION
        mr = reasoning.reason_match(
            priced.get(eid) or {}, sr_ctx=sr, start_ms=g.get("start_ms"), sport_id=sport_id,
            steam_map={lbl: v for (e, lbl), v in steam.items() if e == eid},
            consensus_map={p: n for (e, _m, p), n in consensus.items() if e == eid},
            cal_adj=cal_adj, event_id=eid, tournament=g.get("tournament"))
        cands, held, refused = [], {}, []
        now = int(time.time() * 1000)
        ai_only, dear, against = False, 0, 0
        if STRONG and not any(r.get("basis") == "prices and stats" for r in mr["by_label"].values()):
            state = stats_state(con, g)[0]
            ai_only = state != "found"              # no stats: only the AI's own lookup online can stand in for them
            if ai_only and not ai_allowed(con, eid):
                out.append(({**g, "held": {}, "waiting_stats": True, "no_stats": state == "none"}, []))
                continue
        elif need_stats and not any(r.get("basis") == "prices and stats" for r in mr["by_label"].values()):
            if not ai_allowed(con, eid):
                out.append(({**g, "held": {}, "waiting_stats": True}, []))   # no stats, so no decision yet
                continue
            ai_only = True                      # the person let the AI look this game up online instead
        for label, v in (priced.get(eid) or {}).items():
            r = mr["by_label"].get(label)
            if not r or v.get("cond"):
                continue
            cost = price.cost(v)
            if STRONG:
                if cost is None or cost > max_cost + 1e-9:
                    dear += 1
                    continue
                if r.get("basis") == "prices and stats" and v["ret"] - (1 + r["reasoned_ev"]) > price.STATS_AGAINST:
                    against += 1
                    continue
            counted = v.get("family") in ("corners", "bookings")         # counted, not read off the score
            info = None if is_bb or counted else reasoning._mask_obj(label, v)
            readable = is_bb or counted or info is not None
            why = gate.check({"odds": v.get("odds"), "prob": v.get("prob"), "push": v.get("push_prob"),
                              "start_ms": g.get("start_ms")}, now,
                             v.get("mkt_at") or g.get("saved_at"), r["verdict"], readable)
            if why:
                costly = why == "verdict" and r["verdict"] == "CAUTION" and not r["cons"] and -0.08 <= r["reasoned_ev"] < 0
                if not costly:
                    held[why] = held.get(why, 0) + 1
                if why == "verdict" and not costly:
                    refused.append({"label": label, "family": v.get("family"), "odds": v["odds"], "prob": v["prob"],
                                    "push": v.get("push_prob") or 0, "ev": r["reasoned_ev"]})
                if not costly:
                    continue
            est = r["reasoned_prob"]
            if r.get("basis") == "prices only":
                # Two readings of the same odds: ours, and the chance SportyBet states. Where ours is higher it is misfit (2 to
                # 3 points on one real game), and looking for the highest chance would pick exactly those. So the lower counts.
                est = min(est, v["prob"])
            cands.append({
                "event_id": eid, "match": f'{g["home"]} v {g["away"]}', "home": g["home"], "away": g["away"],
                "start_ms": g.get("start_ms"), "label": label, "family": v.get("family"), "odds": v["odds"], "prob": v["prob"],
                "push": v.get("push_prob") or 0, "mid": v.get("mid"), "spec": v.get("spec") or "",
                "odesc": v.get("odesc") or "", "adjusted": est, "rank_prob": est, "score": r["reasoned_score"],
                "kelly": r.get("kelly_frac") or 0.0, "est_error": r.get("est_error") or 0.0,
                "verdict": r["verdict"], "pros": r["pros"], "cons": r["cons"], "basis": r.get("basis"),
                "move": steam.get((eid, label)), "cost": cost, "costly": bool(why), "_bet": (info["win"], info["push"]) if info else None,
                "sel": {"eventId": eid, "marketId": v.get("mid"), "specifier": v.get("spec") or "",
                        "outcomeId": v.get("oid")}})
        out.append(({**g, "held": held, "refused": refused, "ai_only": ai_only, "dear": dear, "against": against}, one_of_each_bet(cands)))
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
    known = store.get_blob(con, f"sr_match:{mid}")
    covers = (known[0].get("covers") or {}) if known and isinstance(known[0], dict) else {}
    if covers and not any(covers.values()):
        return "none", "Sportradar has no stats for this match"
    if store.get_blob(con, f"sr_asked:{mid}"):
        return "asked", "asked, nothing came back to save"
    return "not asked", "stats not asked for yet"


def ai_allowed(con, event_id):
    """True when the person chose to let the AI look this game up online, because Sportradar has no stats for it."""
    return bool(store.get_blob(con, f"ai_ok:{str(event_id).split(':')[-1]}"))


def needs_stats(con):
    """True when the person asked for stats before any pick. Off to begin with: SportyBet's odds already carry form,
    injuries and results, so the odds are the guide and stats are an extra check."""
    return store.settings(con).get("stats_first") is True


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
