"""Is this the same team, the same player? Sources write names their own way, so a match needs both teams, the league and the day to agree."""
import difflib
import re
import unicodedata

from .features import normalize_team

_NOISE = {"fc", "cf", "sc", "ac", "afc", "cd", "ud", "sd", "rc", "as", "ss", "ssc", "us", "sv", "vfl", "vfb", "tsg", "fsv", "bk", "if", "fk", "sk", "nk", "de", "the", "club", "calcio", "1", "1899", "04", "05"}


_SHORT = {"qpr": "queens park rangers", "m gladbach": "borussia monchengladbach", "sp lisbon": "sporting cp", "sporting lisbon": "sporting cp", "sp braga": "sporting braga",
          "espanol": "espanyol", "la clippers": "los angeles clippers", "la lakers": "los angeles lakers"}


def plain(text):
    text = unicodedata.normalize("NFKD", str(text or "").replace("\u00f8", "o").replace("\u0142", "l").replace("\u00df", "ss"))
    return re.sub(r"[^a-z0-9 ]+", " ", "".join(c for c in text if not unicodedata.combining(c)).lower())


def _words(name):
    name = " ".join(plain(name).split())
    w = _SHORT.get(name, name).split()
    return [x for x in w if x not in _NOISE] or w


def alike(a, b):
    """0 to 1: how much two team names look like one team."""
    best = 0.0
    for x in {a, normalize_team(a)}:
        for y in {b, normalize_team(b)}:
            p, q = _words(x), _words(y)
            if not p or not q:
                continue
            if p == q:
                return 1.0
            short, long_ = sorted((p, q), key=len)
            if all(any(w == v or len(w) >= 3 and v.startswith(w) or len(v) >= 3 and w.startswith(v) for v in long_) for w in short):
                best = max(best, 0.9)
            best = max(best, difflib.SequenceMatcher(None, " ".join(p), " ".join(q)).ratio())
    return best


def same_game(home, away, others, floor=0.55):
    """The index of the one game in others [(home, away)] that is this one, or None. A tie between two games is no match."""
    got = sorted(((min(alike(home, h), alike(away, a)), alike(home, h) + alike(away, a), i) for i, (h, a) in enumerate(others)), reverse=True)
    if not got or got[0][0] < floor or got[0][1] < 1.3 or len(got) > 1 and got[1][0] >= floor and got[1][1] > got[0][1] - 0.15:
        return None
    return got[0][2]


def player(name):
    """'Haaland, Erling (Man City)', 'Erling Haaland' and 'E.Haaland' all become 'e haaland'."""
    name = re.sub(r"\s*\([^)]*\)\s*$", "", str(name or "")).strip()
    if "," in name:
        last, first = (x.strip() for x in name.split(",", 1))
    elif re.match(r"^[^\W\d_]\.", name):
        first, last = name.split(".", 1)
    else:
        first, _, last = name.partition(" ")
    first, last = plain(first).split(), plain(last).split()
    if not last:
        return " ".join(first)
    return f"{first[0][0] if first else ''} {' '.join(last)}".strip()
