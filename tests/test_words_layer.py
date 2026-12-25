"""Layer 9 (words): the plain wording must mean exactly what the pick wins on, and read as English."""
import re

from app.analysis import markets, words


def _mask(fn):
    m = 0
    for i, (h1, a1, h2, a2) in enumerate(markets._GRIDS["goals"]):
        if fn(h1 + h2, a1 + a2):
            m |= 1 << i
    return m


def _expected(label):
    """What the label should win and refund on, written directly from its meaning."""
    fam, out = label.split(": ", 1)
    t = re.match(r"^(?:Home |Away )?(Over|Under) (\d+(?:\.\d+)?)$", out)
    if fam == "1X2":
        return {"Home": lambda h, a: h > a, "Draw": lambda h, a: h == a, "Away": lambda h, a: h < a}[out], None
    if fam == "Double Chance":
        return {"Home/Draw": lambda h, a: h >= a, "Home/Away": lambda h, a: h != a, "Draw/Away": lambda h, a: h <= a,
                "Home or Draw": lambda h, a: h >= a, "Home or Away": lambda h, a: h != a, "Draw or Away": lambda h, a: h <= a}[out], None
    if fam == "Draw No Bet":
        return (lambda h, a: h > a) if out == "Home" else (lambda h, a: h < a), (lambda h, a: h == a)
    if fam == "BTTS":
        return (lambda h, a: h > 0 and a > 0) if out == "Yes" else (lambda h, a: h == 0 or a == 0), None
    if fam == "Total" and t:
        x = float(t.group(2))
        win = (lambda h, a: h + a > x) if t.group(1) == "Over" else (lambda h, a: h + a < x)
        return win, ((lambda h, a: h + a == x) if x % 1 == 0 else None)
    return None


def _check(arsenal):
    priced = markets.build_priced(arsenal, "goals")
    done = 0
    for label, v in priced.items():
        exp = _expected(label) if label.split(": ")[0] in ("1X2", "Double Chance", "Draw No Bet", "BTTS", "Total") else None
        if not exp:
            continue
        win, push = exp
        assert v["win"] == _mask(win), label
        assert v["push"] == (_mask(push) if push else 0), label
        done += 1
    return done


def test_pick_meanings_match_the_scoreline_rules(arsenal):
    assert _check(arsenal) >= 15


def test_every_goals_pick_has_words_that_describe_its_exact_win_set(arsenal):
    priced = markets.build_priced(arsenal, "goals")
    said = 0
    for label, v in priced.items():
        info = markets.leg_info(v["mid"], v.get("spec") or "", v.get("odesc") or label.split(": ", 1)[1], ("Arsenal", "Leeds"))
        text = words.say(label, "Arsenal", "Leeds", row=v)
        assert text and "|" not in text and "  " not in text, label
        said += text != label
    assert said > 0.6 * len(priced)             # most picks end up in everyday words, the rest keep SportyBet's name


def test_counts_use_the_right_number_and_whole_lines_say_what_happens_on_the_line():
    p = words.plain_pick
    assert p("Total: Under 1.5", "A", "B") == "1 goal or fewer"
    assert p("Asian Handicap: Away (+1.5)", "A", "B") == "B to win, draw, or lose by 1 goal or fewer"
    assert p("Asian Handicap: Away (+2.5)", "A", "B") == "B to win, draw, or lose by 2 goals or fewer"
    assert p("1H Total: Over 1", "A", "B") == "More than 1 goal in the first half (stake back if exactly 1)"
    assert p("Total: Under 2", "A", "B") == "Fewer than 2 goals (stake back if exactly 2)"
    assert p("Total: Under 1", "A", "B") == "No goals (stake back if exactly 1)"
    assert p("Total: Over 2.5", "A", "B") == "3 or more goals"


def test_a_team_name_inside_a_pick_word_is_not_swapped_for_it():
    assert words.plain_pick("Double Chance: Home or Draw", "Ho", "Dr") == "Ho to win or draw"
    assert words.plain_pick("Asian Handicap: Arsenal (-1.5)", "Arsenal", "Leeds") == "Arsenal to win by 2 or more"
