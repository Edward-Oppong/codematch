"""Layers 2 and 3 (pricing and meaning): the same bet offered twice keeps its better price, two different bets never
share a label, and the win masks agree with plain scoreline rules."""
import collections

from app.analysis import markets


def test_correct_score_offered_twice_keeps_the_better_price(arsenal):
    priced = markets.build_priced(arsenal, "goals")
    p = priced["Correct Score: 0:0"]
    assert p["odds"] == 12.5 and p["mid"] == "45"          # market 45 pays 12.50, market 41 only 12.00
    assert priced["Correct Score: 1:0"]["odds"] == 6.3


def test_labels_only_collide_when_the_bets_are_identical(arsenal):
    names = (arsenal["homeTeamName"], arsenal["awayTeamName"])
    seen = collections.defaultdict(set)
    for m in arsenal["markets"]:
        for o in m["outcomes"]:
            if o.get("isActive") != 1 or float(o["odds"]) <= 1:
                continue
            r = markets._masks(m["id"], m.get("specifier") or "", o.get("desc", ""), *names)
            if r:
                seen[(r[0], f"{r[1]}: {o['desc']}")].add((r[2], r[3]))
    clashes = {k: v for k, v in seen.items() if len(v) > 1}
    assert not clashes, f"different bets share a label: {list(clashes)[:3]}"


def test_main_market_masks_match_plain_scoreline_rules(arsenal):
    names = (arsenal["homeTeamName"], arsenal["awayTeamName"])
    cells = markets._GRIDS["goals"]

    def mask(f):
        return sum(1 << i for i, (h1, a1, h2, a2) in enumerate(cells) if f(h1 + h2, a1 + a2))

    rules = {("1", "", "Home"): lambda h, a: h > a, ("1", "", "Draw"): lambda h, a: h == a,
             ("1", "", "Away"): lambda h, a: h < a, ("29", "", "Yes"): lambda h, a: h > 0 and a > 0,
             ("29", "", "No"): lambda h, a: h == 0 or a == 0, ("18", "total=2.5", "Over 2.5"): lambda h, a: h + a > 2.5,
             ("18", "total=2.5", "Under 2.5"): lambda h, a: h + a < 2.5}
    have = {(m["id"], m.get("specifier") or ""): {o["desc"] for o in m["outcomes"]} for m in arsenal["markets"]}
    checked = 0
    for (mid, spec, desc), f in rules.items():
        if desc in have.get((mid, spec), ()):
            assert markets._masks(mid, spec, desc, *names)[2] == mask(f), (mid, spec, desc)
            checked += 1
    assert checked >= 6
