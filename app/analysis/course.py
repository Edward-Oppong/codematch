"""Bets that hang on how a game went, not only on how it ended: who led by how much, goals in a row, early goals, every quarter, overtime.

First what the score alone proves, then the quarters or the order of the goals when they are known. Anything else stays None: nothing is guessed."""
import re

GOALS = re.compile(r"^(any|home|away)(?: team)?(?: to)? lead by (\d+) goals?", re.I)
ROW = re.compile(r"^(home|away|any)(?: team)?(?: to)? score (\d+) or more goals in a row", re.I)
QUARTERS = re.compile(r"^(home|away|any team|team)(?: team)? to win all quarters", re.I)
HALVES = re.compile(r"^(home|away)(?: team)?(?: to)? win both halves", re.I)


def _yes(pick, happened):
    """The pick is Yes or No (or None for 'nobody')."""
    if happened is None:
        return None
    p = pick.strip().lower()
    if p in ("yes", "no"):
        return "won" if (p == "yes") == happened else "lost"
    return None


def _run(h, a, goals, side, n):
    """Did this side score n in a row? None when the score cannot tell."""
    mine, theirs = (h, a) if side == "h" else (a, h)
    if mine < n:
        return False
    if goals is not None:
        best = now = 0
        for s, _ in goals:
            now = now + 1 if s == side else 0
            best = max(best, now)
        return best >= n
    return True if -(-mine // (theirs + 1)) >= n else None


def _led(res, goals, side, n):
    """Did this side lead by n at any time?"""
    h1, a1, h2, a2 = res
    sign = 1 if side == "h" else -1
    if max(sign * (h1 - a1), sign * (h1 + h2 - a1 - a2)) >= n:
        return True
    if (h1 + h2 if side == "h" else a1 + a2) < n:
        return False
    if goals is None:
        return None
    lead = 0
    for s, _ in goals:
        lead += 1 if s == side else -1
        if lead >= n:
            return True
    return False


def _either(x, y):
    return True if x or y else None if x is None or y is None else False


def status(leg, res, periods=None):
    """'won', 'lost' or None. res: (h1, a1, h2, a2). periods: quarters and overtime of a basketball game, or {'goals': [(h or a, minute)]} of a football game."""
    if res is None:
        return None
    name, pick, per = (leg.get("market") or "").strip(), leg.get("pick") or "", periods or {}
    h, a = res[0] + res[2], res[1] + res[3]
    goals = per.get("goals")
    if goals is not None and (sum(s == "h" for s, _ in goals), sum(s == "a" for s, _ in goals)) != (h, a):
        goals = None                                             # the log and the score disagree: only the score counts
    side = lambda w: "h" if w.lower().startswith("home") else "a"
    m = GOALS.match(name)
    if m:
        n = int(m[2])
        if n == 1 and m[1].lower() == "any":
            return _yes(pick, h + a > 0)                          # the first goal puts somebody ahead
        return _yes(pick, _either(_led(res, goals, "h", n), _led(res, goals, "a", n)) if m[1].lower() == "any" else _led(res, goals, side(m[1]), n))
    m = ROW.match(name)
    if m:
        n = int(m[2])
        return _yes(pick, _either(_run(h, a, goals, "h", n), _run(h, a, goals, "a", n)) if m[1].lower() == "any" else _run(h, a, goals, side(m[1]), n))
    if "early goals" in name.lower():
        line = re.search(r"([\d.]+)", pick)
        minute = re.search(r"minsnr=(\d+)", leg.get("specifier") or "")
        if not line:
            return None
        line, over = float(line[1]), None
        need = int(line - 0.5)                                    # Over 1.5 also wins with 1 goal in the first 10 minutes
        if h + a > line:
            over = True
        elif h + a < need:
            over = False
        elif goals is not None and minute and all(t is not None for _, t in goals):
            over = sum(t <= int(minute[1]) for _, t in goals) >= need
        return None if over is None else "won" if over == pick.lower().startswith("over") else "lost"
    if re.match(r"double chance - 1up", name, re.I):
        p = pick.lower()
        final = {"home or draw": h >= a, "draw or away": a >= h, "home or away": h != a}.get(p)
        if final is None:
            return None
        led = _led(res, goals, "h", 1) if p == "home or draw" else _led(res, goals, "a", 1) if p == "draw or away" else h + a > 0
        got = _either(final, led)
        return None if got is None else "won" if got else "lost"
    m = QUARTERS.match(name)
    if m:
        qs = [tuple(q) for q in per.get("quarters") or []]
        def won(s):
            sign = 1 if s == "h" else -1
            if sign * (res[0] - res[1]) <= 0 or sign * (res[2] - res[3]) <= 0:
                return False                                     # whoever wins all four quarters wins both halves
            return all(sign * (x - y) > 0 for x, y in qs) if len(qs) == 4 else None
        who = m[1].lower()
        if who == "team":                                         # Home, Away or None
            x, y, p = won("h"), won("a"), pick.strip().lower()
            got = _either(x, y) if p == "none" else x if p.startswith("home") else y if p.startswith("away") else None
            return None if got is None else "won" if got != (p == "none") else "lost"
        return _yes(pick, _either(won("h"), won("a")) if who.startswith("any") else won(side(who)))
    m = HALVES.match(name)
    if m and leg.get("sport_id") == "sr:sport:2":
        sign = 1 if side(m[1]) == "h" else -1
        if sign * (res[0] - res[1]) <= 0 or sign * (res[2] - res[3]) <= 0:
            return _yes(pick, False)
        return _yes(pick, not per["went_ot"]) if "went_ot" in per else None       # with overtime the second half alone was not won
    if name.lower().startswith(("will there be overtime", "overtime")) and "went_ot" in per:
        return _yes(pick, bool(per["went_ot"]))
    return None


def now(ev):
    """The state of a game that is being played, from SportyBet's own page of it: {res, score, minute, status}, or None."""
    from ..sources.sportybet.parse import parts_of
    said = str(ev.get("matchStatus") or "")
    got = parts_of(ev)
    if not got or said in ("Ended", "") or said.lower().startswith("not start"):
        return None
    if (ev.get("sport") or {}).get("id") == "sr:sport:2":
        first, rest = got[:2] if len(got) > 2 else got[:1], got[2:] if len(got) > 2 else got[1:]
    else:
        first, rest = got[:1], got[1:2]
    res = [sum(p[i] for p in part) for part in (first, rest) for i in (0, 1)]
    minute = re.match(r"(\d+)", str(ev.get("playedSeconds") or ""))
    return {"res": res, "score": f"{res[0] + res[2]}:{res[1] + res[3]}", "minute": int(minute[1]) if minute and ":" in str(ev.get("playedSeconds")) else None, "status": said}
