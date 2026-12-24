"""Picks that are the same bet in disguise: weigh them and keep one.

Two ticked picks on one game can be one bet in different clothes: "Home or draw" wins every time "Home win" does,
"Over 1.5" wins every time "Over 2.5" does, and "Home win" against "Away win" can never both win. A slip with both
only adds risk or gets refused, so the choice is made here, from the picks' own numbers, not left to the user.

Rule, per group of related picks on one game:
  1. the pick with the better expected return wins (SportyBet's own chance times its odds, refunds counted);
  2. when two are within TIE of each other, the mode decides: 'safe' keeps the one that wins more often,
     'pays' keeps the one that pays more;
  3. identical bets keep the better price.
"""
from . import markets, reasoning, words
from .today import TIE

_SQL = """SELECT label, odds, prob, ret, odesc, mid, spec, oid FROM picks
          WHERE event_id=? AND mid=? AND spec=? AND oid=?"""


def _row(con, sel):
    r = con.execute(_SQL, (sel["eventId"], sel["marketId"], sel.get("specifier") or "", sel["outcomeId"])).fetchone()
    if not r:
        return None
    row = dict(r)
    info = reasoning._mask_obj(row["label"], row)
    if info is None or row["prob"] is None or row["ret"] is None:
        return None
    return {"sel": sel, **row, "info": info}


def _groups(rows):
    """Connected groups of picks that are the same bet, nested, or opposite (they can't both win)."""
    left, out = list(rows), []
    while left:
        group, frontier = [left.pop(0)], None
        frontier = list(group)
        while frontier:
            cur = frontier.pop()
            for o in list(left):
                if markets.relation(cur["info"], o["info"]) in ("same", "a_covers_b", "b_covers_a", "conflict"):
                    left.remove(o)
                    group.append(o)
                    frontier.append(o)
        out.append(group)
    return out


def _pick_one(group, mode):
    if all(r["info"]["win"] == group[0]["info"]["win"] and r["info"]["push"] == group[0]["info"]["push"] for r in group):
        return max(group, key=lambda r: r["odds"])        # the same bet several times: the best price, whatever the mode
    top = max(r["ret"] for r in group)
    near = [r for r in group if r["ret"] >= top - TIE]
    key = (lambda r: (r["prob"], r["ret"])) if mode == "safe" else (lambda r: (r["odds"], r["ret"]))
    return max(near, key=key)


def _say(keep, drop, kind, home, away):
    name = lambda r: words.plain_pick(r["label"], home, away)
    k, d = name(keep), name(drop)
    if kind == "same":
        return f"{k} and {d} are the same bet, so {k} is used at the better price."
    if kind == "opposite":
        return f"{k} and {d} can't both win, so only {k} is used ({words.chance(keep['prob'])} against {words.chance(drop['prob'])})."
    safer = keep["prob"] >= drop["prob"]
    reason = ("it wins more often for a similar return" if safer and abs(keep["ret"] - drop["ret"]) < TIE
              else "it pays more for a similar chance" if abs(keep["ret"] - drop["ret"]) < TIE
              else "it returns more per 1 staked")
    return f"{k} already wins whenever {d} wins or the reverse, so only one is needed: {k} was kept because {reason}."


def weigh(con, sels, mode="safe"):
    """(kept selections in their original order, notes). One note per dropped pick:
    {"kept": label, "dropped": label, "kind": same|nested|opposite, "why": sentence}.
    Picks that can't be read (other sports, unknown games) are always kept."""
    by_game, rows = {}, {}
    for s in sels:
        r = _row(con, s)
        if r:
            rows[id(s)] = r
            by_game.setdefault(s["eventId"], []).append(r)
    drop, notes = set(), []
    for eid, game_rows in by_game.items():
        if len(game_rows) < 2:
            continue
        ev = con.execute("SELECT home, away FROM events WHERE event_id=?", (eid,)).fetchone()
        home, away = (ev["home"], ev["away"]) if ev else ("", "")
        for group in _groups(game_rows):
            if len(group) < 2:
                continue
            keep = _pick_one(group, mode)
            for r in group:
                if r is keep:
                    continue
                rel = markets.relation(keep["info"], r["info"])
                kind = "same" if rel == "same" else "opposite" if rel == "conflict" else "nested"
                drop.add(id(r["sel"]))
                notes.append({"kept": keep["label"], "dropped": r["label"], "kind": kind,
                              "why": _say(keep, r, kind, home, away)})
    return [s for s in sels if id(s) not in drop], notes
