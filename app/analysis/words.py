"""Picks and reasons in everyday English. Anything not recognised is shown as SportyBet names it, or left for
'More detail', so the wording never claims to know more than it does."""
import functools
import re

_PERIODS = {"1H": " in the first half", "2H": " in the second half", "1Q": " in the first quarter",
            "2Q": " in the second quarter", "3Q": " in the third quarter", "4Q": " in the fourth quarter"}
_OU = re.compile(r"^(Over|Under) (\d+(?:\.\d+)?)$")
_HCP = re.compile(r"^(Home|Away) \(?([+-]?\d+(?:\.\d+)?)\)?$")


def _count(n, unit):
    """'1 goal', '2 goals', 'no goals': a count with its unit in the right number."""
    return f"{n:g} {unit[:-1] if n == 1 else unit}"


def plain_pick(label, home, away, basketball=False):
    """'Double Chance: Home or Draw' -> 'Arsenal to win or draw'."""
    if ": " not in (label or ""):
        return label or ""
    prefix, out = label.split(": ", 1)
    named = out
    for name, word in sorted(((home, "Home"), (away, "Away")), key=lambda x: -len(x[0] or "")):
        if name:
            out = re.sub(r"(?<!\w)" + re.escape(name) + r"(?!\w)", word, out)   # whole words only: a team called "Ho" is not "Home"
    base, when = prefix.replace(" (incl. OT)", ""), ""
    if base[:2] in _PERIODS and base[2:3] == " ":
        base, when = base[3:], _PERIODS[base[:2]]
    team = {"Home": home, "Away": away}
    said = None
    if base in ("1X2", "Winner"):
        said = "A draw" if out == "Draw" else f"{team[out]} to win" if out in team else None
    elif base == "Double Chance":
        said = {"Home or Draw": f"{home} to win or draw", "Draw or Away": f"{away} to win or draw",
                "Home or Away": "Either team to win (no draw)"}.get(out.replace("/", " or "))
    elif base == "Draw No Bet" and out in team:
        said = f"{team[out]} to win (stake back if it's a draw)"
    elif base == "BTTS":
        said = {"Yes": "Both teams to score", "No": "At least one team does not score"}.get(out)
    elif base in ("Handicap", "Asian Handicap"):
        m = _HCP.match(out)
        if m:
            side, line = team[m.group(1)], float(m.group(2))
            whole = abs(line) - 0.5
            unit = "points" if basketball else "goals"
            if line % 1 == 0.5 and line < 0:
                said = f"{side} to win by {int(whole) + 1} or more"
            elif line == 0.5:
                said = f"{side} to win or draw"
            elif line % 1 == 0.5:
                said = f"{side} to win, draw, or lose by {_count(int(whole), unit)} or fewer"
    else:
        said = _totals(base, out, home, away, basketball)
    if said is None:
        return f"{prefix}: {named}"
    said, _, note = said.partition("|")
    return said + when + note


def _totals(base, out, home, away, basketball):
    who, unit = None, None
    for word, plain in (("Corners", "corners"), ("Bookings", "cards")):
        if base in (f"Total {word}", f"Home {word}", f"Away {word}"):
            who, unit = base.split(" ")[0], plain
    if base in ("Total", "Home Total", "Away Total"):
        who, unit = base.split(" ")[0], "points" if basketball else "goals"
    m = _OU.match(out.replace("Home ", "").replace("Away ", ""))
    if not unit or not m:
        return None
    over, x = m.group(1) == "Over", float(m.group(2))
    if x % 1 == 0.5:
        n = int(x + 0.5) if over else int(x - 0.5)
        count = f"{n} or more {unit}" if over else (f"no {unit}" if n == 0 else f"{_count(n, unit)} or fewer")
    elif over:
        count = f"more than {_count(x, unit)}| (stake back if exactly {x:g})"
    else:
        count = f"fewer than {_count(x, unit)}" if x != 1 else f"no {unit}"
        count += f"| (stake back if exactly {x:g})"
    if who == "Total":
        return count[0].upper() + count[1:]
    return f"{home if who == 'Home' else away} to get {count}"


_REASONS = [
    (r"^(Home|Away) recent form strong", "{team} in good form"),
    (r"^(Home|Away) recent form weak", "{team} in poor form"),
    (r"^Confirmed XI alert: (Home|Away) missing (.+)", "{team} are missing {2}"),
    (r"^(Home|Away) usual XI rotated", "{team} keep changing their line up"),
    (r"^Usual XI quality edge", "The usual line up is much stronger"),
    (r"^Venue edge", "Much higher in the table for home and away games"),
    (r"^Venue table gap against", "Lower in the table than the opponent"),
    (r"^H2H favors (Home|Away)", "{team} have won more of the past meetings"),
    (r"^Dominant (attacker|basketball)", "The favourite is much stronger"),
    (r"^High-scoring trend", "Recent games have had many goals"),
    (r"^Low-scoring trend", "Recent games have had few goals"),
    (r"^Open H2H", "Past meetings had many goals"),
    (r"^Tight H2H", "Past meetings had few goals"),
    (r"^Both teams active", "Both teams have been scoring"),
    (r"^Low recent BTTS", "A team often fails to score"),
    (r"^High corner pace", "These teams win many corners"),
    (r"^Low corner pace", "These teams win few corners"),
    (r"^(Home|Away) wins corner volume", "{team} win more corners"),
    (r"^High card tempo", "These teams get many cards"),
    (r"^Clean discipline", "These teams get few cards"),
    (r"^Blowout risk", "One side is far stronger, so this can fail badly"),
    (r"^Anti-steam", "The odds have moved against this pick"),
    (r"^Sharp steam", "The odds have moved towards this pick"),
    (r"^Pricing trap", "The price looks poor for the chance"),
]


def plain_reasons(notes, home, away):
    """The notes that have an everyday wording, in order, without repeats."""
    out = []
    for note in notes or ():
        for pattern, text in _REASONS:
            m = re.match(pattern, note)
            if m:
                side = m.group(1) if m.groups() else None
                extra = m.group(2) if len(m.groups()) > 1 else ""
                said = text.replace("{team}", {"Home": home, "Away": away}.get(side, "")).replace("{2}", extra)
                if said not in out:
                    out.append(said)
                break
    return out


def in_ten(p):
    """0.82 -> 'about 8 times in 10'."""
    if p is None:
        return "chance unknown"
    if p >= 0.95:
        return "more than 9 times in 10"
    if p < 0.1:
        return "less than 1 time in 10"
    n = round(p * 10)
    return f"about {n} time{'s' if n != 1 else ''} in 10"


def chance(p):
    """A slip's chance in words: 'about 5 times in 10', or '1 time in 40' for long shots."""
    if p is None:
        return "chance unknown"
    if p >= 0.15:
        return in_ten(p)
    return f"about 1 time in {round(1 / p):,}" if p > 0 else "almost never"


# ---- reading a pick from what it MEANS -----------------------------------------------------------------------
# SportyBet names hundreds of markets; the wording above knows the common ones. For the rest the pick's win set (the
# final scores it wins on, from markets.py) is described directly, so any full-time goals pick can be put in words.

def _atoms(h, a):
    """Plain-English conditions on the final score, simplest first: (words, test(home goals, away goals))."""
    out = [(f"{h} to win", lambda x, y: x > y), ("a draw", lambda x, y: x == y), (f"{a} to win", lambda x, y: x < y),
           (f"{h} to win or draw", lambda x, y: x >= y), (f"{a} to win or draw", lambda x, y: x <= y),
           (f"{h} or {a} to win (no draw)", lambda x, y: x != y)]
    for n in range(1, 8):
        out.append((f"{n} goals or more" if n > 1 else "1 goal or more", lambda x, y, n=n: x + y >= n))
        out.append((f"{n} goals or fewer" if n > 1 else "1 goal or fewer", lambda x, y, n=n: x + y <= n))
    out += [("no goals", lambda x, y: x + y == 0), ("both teams to score", lambda x, y: x > 0 and y > 0),
            ("at least one team not to score", lambda x, y: x == 0 or y == 0)]
    for name, i in ((h, 0), (a, 1)):
        for n in range(1, 5):
            out.append((f"{name} to score {n} or more" if n > 1 else f"{name} to score", lambda x, y, n=n, i=i: (x, y)[i] >= n))
        for n in range(0, 4):
            out.append((f"{name} to score {n} or fewer" if n else f"{name} not to score", lambda x, y, n=n, i=i: (x, y)[i] <= n))
    for n in range(0, 8):
        out.append((f"exactly {n} goals" if n != 1 else "exactly 1 goal", lambda x, y, n=n: x + y == n))
    for lo in range(1, 6):
        for hi in range(lo + 1, 8):
            out.append((f"{lo} to {hi} goals", lambda x, y, lo=lo, hi=hi: lo <= x + y <= hi))
    for n in range(1, 7):
        out.append((f"{h} to win by {n} or more", lambda x, y, n=n: x - y >= n))
        out.append((f"{a} to win by {n} or more", lambda x, y, n=n: y - x >= n))
        out.append((f"{h} to win by exactly {n}", lambda x, y, n=n: x - y == n))
        out.append((f"{a} to win by exactly {n}", lambda x, y, n=n: y - x == n))
        out.append((f"{h} not to win by {n} or more", lambda x, y, n=n: x - y < n))
        out.append((f"{a} not to win by {n} or more", lambda x, y, n=n: y - x < n))
    for n in range(0, 7):
        out.append((f"anything but exactly {n} goals" if n != 1 else "anything but exactly 1 goal", lambda x, y, n=n: x + y != n))
    out.append(("not both teams to score 2 or more", lambda x, y: not (x >= 2 and y >= 2)))
    out.append(("both teams to score 2 or more", lambda x, y: x >= 2 and y >= 2))
    return out


def describe(info, home="", away=""):
    if not info or info.get("family") != "goals":
        return None
    return _describe(info["win"], info["push"], home, away)


@functools.lru_cache(maxsize=20000)
def _describe(win_set, push_set, home, away):
    """A full-time goals pick put in words from its win set, or None when it depends on the half-time score or isn't
    a goals pick. Exact by construction: the words are the shortest conditions that win on exactly the same scores."""
    from . import markets
    win = push = when = None
    for suffix, cell_of in ((" ", lambda h1, a1, h2, a2: (h1 + h2, a1 + a2)),
                            (" in the first half", lambda h1, a1, h2, a2: (h1, a1)),
                            (" in the second half", lambda h1, a1, h2, a2: (h2, a2))):
        w, p = {}, {}
        for i, g in enumerate(markets._GRIDS["goals"]):
            cell = cell_of(*g)
            w.setdefault(cell, set()).add((win_set >> i) & 1)
            p.setdefault(cell, set()).add((push_set >> i) & 1)
        if all(len(v) == 1 for v in w.values()) and all(len(v) == 1 for v in p.values()):
            win, push, when = w, p, suffix.strip()
            break
    if win is None:
        return None                                   # the answer needs both halves (half-time/full-time combos)
    cells = sorted(win)
    target = frozenset(c for c in cells if 1 in win[c])
    if not target:
        return None
    names = (home or "Home", away or "Away")
    atoms = [(t, frozenset(c for c in cells if f(*c))) for t, f in _atoms(*names)]
    refund = frozenset(c for c in cells if 1 in push[c])
    on = next((t for t, m in atoms if m == refund), None) if refund else None
    back = "" if not refund else f" (stake back on {on})" if on else " (stake back if it lands on the line)"
    if len(target) == 1:
        h_, a_ = next(iter(target))
        return (f"{when.capitalize()} score {h_}:{a_}" if when else f"Final score {h_}:{a_}") + back
    text = next((t for t, m in atoms if m == target), None)
    if text is None:
        text = next((f"{t1} and {t2}" for i, (t1, m1) in enumerate(atoms) for t2, m2 in atoms[i + 1:]
                     if m1 & m2 == target and not (m1 <= m2 or m2 <= m1)), None)
    if text is None:
        return None
    text = text[0].upper() + text[1:] + (f" {when}" if when else "")
    return text + back


_CODE_TOTAL = re.compile(r"(?P<who>.*?)\s*Over/Under \(incl\. overtime\) [\d.]+: (?P<side>Over|Under) (?P<n>[\d.]+)")


def say(label, home, away, row=None, basketball=False):
    """The pick in plain words: the known wording first, then (football) the meaning-based description, then
    SportyBet's own name."""
    text = plain_pick(label, home, away, basketball)
    raw = _CODE_TOTAL.fullmatch(text) if basketball else None              # a code's own wording, of a game that is not saved here
    if raw:
        who = (raw["who"] or "").strip()
        return f'{who + " to score" if who else "Both teams together score"} {"more" if raw["side"] == "Over" else "fewer"} than {raw["n"]} points'
    if basketball or ":" not in text or not row or not row.get("mid"):
        return text
    from . import markets
    info = markets.leg_info(row["mid"], row.get("spec") or "", row.get("odesc") or
                            (label.split(": ", 1)[1] if ": " in label else label), (home, away))
    return describe(info, home, away) or text
