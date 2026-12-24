"""Overlap finder: picks in the same game of one code that repeat, contain or contradict each other.
Only same-game pairs can overlap, so every pair is checked inside its game."""
from . import markets, words
from .codes import leg_info


def _name(leg, info):
    home, _, away = (leg.get("match") or "").partition(" v ")
    bb = str(leg.get("sport_id") or "") == "sr:sport:2"
    label = (info or {}).get("label") or f'{leg.get("market", "")}: {leg.get("pick", "")}'
    return words.plain_pick(label, home, away, bb)


def find(legs):
    """Pairs of legs on the same game that are not independent. Each: {match, a, b, kind, why}.
    kind is one of same, nested, opposite, overlap."""
    by_game = {}
    for l in legs:
        by_game.setdefault(l["event_id"], []).append(l)
    out = []
    for eid, ls in by_game.items():
        infos = [leg_info(l) for l in ls]
        for i in range(len(ls)):
            for j in range(i + 1, len(ls)):
                a, b = ls[i], ls[j]
                same_key = a.get("sel_key") is not None and a.get("sel_key") == b.get("sel_key")
                rel = "same" if same_key else (markets.relation(infos[i], infos[j]) if infos[i] and infos[j] else "unrelated")
                if rel == "unrelated":
                    continue
                na, nb = _name(a, infos[i]), _name(b, infos[j])
                if rel == "same":
                    kind, why = "same", f"{na} is in the code twice."
                elif rel == "conflict":
                    kind, why = "opposite", f"{na} and {nb} cannot both win, so this code cannot win."
                elif rel in ("a_covers_b", "b_covers_a"):
                    wide, tight = (na, nb) if rel == "a_covers_b" else (nb, na)
                    kind = "nested"
                    why = f"{tight} is the tighter pick: whenever it wins, {wide} wins too. Together they win as often as {tight} alone."
                else:
                    kind, why = "overlap", f"{na} and {nb} often win together, so their chances are not independent and the code's chance is an estimate."
                out.append({"match": a.get("match"), "a": na, "b": nb, "kind": kind, "why": why})
    order = {"opposite": 0, "same": 1, "nested": 2, "overlap": 3}
    return sorted(out, key=lambda p: order[p["kind"]])
