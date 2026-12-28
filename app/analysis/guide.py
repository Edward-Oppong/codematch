"""What each bet means, for the AI and for the person.

wins_when(): what has to happen, in words. For a bet the app can read into scores the words are worked out from the exact scores it wins
on, so they are right by construction. For any other bet they are SportyBet's own rule for that market, saved with the game.
relations(): how the options of one game hang together, worked out from the same scores: which one wins whenever another wins, and which
two can never win together.
"""
import re

from . import words

MAX_RULE = 220


def clean_rule(text):
    """SportyBet's rule text on one line, cut at a sentence. It is data from outside, so nothing but plain characters stays."""
    text = re.sub(r"[^\w\s.,:;%()+\-/'\"?&]", " ", re.sub(r"<[^>]+>", " ", str(text or "")))
    text = " ".join(text.split())
    if len(text) <= MAX_RULE:
        return text
    cut = text[:MAX_RULE]
    return cut[:cut.rfind(". ") + 1] if ". " in cut else cut.rsplit(" ", 1)[0]


def save_rules(con, ev):
    """Keep SportyBet's rule for every kind of market in this game."""
    sport = "bb" if ((ev.get("sport") or {}).get("id") or "") == "sr:sport:2" else "fb"
    rows = {}
    for m in ev.get("markets") or []:
        rule = clean_rule(m.get("marketGuide"))
        if rule and str(m.get("id")) not in rows:
            rows[str(m["id"])] = (sport, str(m["id"]), rule)
    con.executemany("INSERT OR REPLACE INTO market_rules VALUES(?,?,?)", list(rows.values()))


def rule(con, sport, mid):
    r = con.execute("SELECT rule FROM market_rules WHERE sport=? AND mid=?", (sport, str(mid))).fetchone()
    return r["rule"] if r else None


def rules(con, sport):
    return {r["mid"]: r["rule"] for r in con.execute("SELECT mid, rule FROM market_rules WHERE sport=?", (sport,))}


def _info(c):
    """The scores this football bet wins on, or None. c: {label, mid, spec, odesc, ...}."""
    if c.get("raw") or not c.get("mid"):
        return None
    from . import markets
    return markets.leg_info(c["mid"], c.get("spec") or "", c.get("odesc") or (c.get("label") or "").split(": ", 1)[-1])


def wins_when(con, c, home, away, bb=False):
    """(what has to happen for this bet to win, True when the app worked it out itself)."""
    label = c.get("label") or ""
    said = words.say(label, home, away, {**c, "odesc": c.get("odesc") or ""}, bb)
    if not c.get("raw") and said and said != label and not said.startswith(label.split(": ", 1)[0] + ": "):
        return said, True
    text = rule(con, "bb" if bb else "fb", c.get("mid"))
    pick = c.get("odesc") or label.split(": ", 1)[-1]
    if text:
        return f'"{pick}" in this market. The rule: {text}', False
    return None, False


def relations(options):
    """Plain facts on how the numbered football bets of one game relate, from the exact scores they win on. options: the bets in the order they are numbered."""
    from . import markets
    info, out = [_info(c) for c in options], []
    for i in range(len(options)):
        for j in range(i + 1, len(options)):
            a, b = info[i], info[j]
            if not a or not b or a.get("family") != b.get("family"):
                continue
            try:
                if not a["win"] & b["win"]:
                    out.append(f"Options {i + 1} and {j + 1} can never both win.")
                elif markets.covers(a, b):
                    out.append(f"Option {i + 1} is safe whenever option {j + 1} wins.")
                elif markets.covers(b, a):
                    out.append(f"Option {j + 1} is safe whenever option {i + 1} wins.")
            except (KeyError, TypeError):
                continue
    return out
