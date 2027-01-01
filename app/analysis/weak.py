"""Why a pick is weak or badly priced, in a sentence or two a beginner understands (Eddie, 1 Jan 2027).

Only from what is saved: the chance, what the odds of the whole game say (dossier.picture) and the season stats when they were fetched. No AI, so it costs
nothing and says the same every time. A game that is not saved says so.
"""
import re

from . import bet_types, dossier, shared

_LINE = re.compile(r"(?:total|hcp|handicap)=(-?\d+(?:\.\d+)?)")


def _often(p):
    """0.61 -> 'about 6 times in 10'."""
    n = round(10 * p)
    return f"about {n} time{'s' if n != 1 else ''} in 10" if 1 <= n <= 9 else "almost every time" if n > 9 else f"about {max(1, round(100 * p))} time{'s' if round(100 * p) != 1 else ''} in 100"


def _form(results):
    got = [x for x in re.findall(r"[WDL]", str(results or "").upper())][-5:]
    return f"It won {got.count('W')} of its last {len(got)} games." if len(got) >= 3 else None


def _football(label, side, home, away, pic, stats, line):
    team = {"home": home, "away": away}.get(side)
    low = label.lower()
    half = bet_types._HALF.search(label)
    eh, ea = pic.get("expected_goals_home"), pic.get("expected_goals_away")
    out = []
    if half:
        out.append("It is about one half only, so there is little time for it to happen." if "over" in low or side else "It is about one half only, where one goal can change it.")
    elif re.search(r"corner|booking|card", low):
        return []
    elif re.search(r"both teams to score|btts|gg/ng", low) and "&" not in low:
        p = pic.get("both_teams_score_pct")
        if p is not None:
            out.append(f"By the odds both teams score in {p}% of games like this.")
    elif re.search(r"\b(over|under)\b", low) and eh is not None:
        n = eh if side == "home" else ea if side == "away" else eh + ea
        out.append(f"The odds expect about {n:.1f} goal{'s' if f'{n:.1f}' != '1.0' else ''} {'from ' + team if team else 'in this game'}" + (f", and the line is {line:g}." if line is not None else "."))
    elif re.search(r"handicap|margin|lead by", low):
        if pic.get("likeliest_scores"):
            out.append(f"By the odds the likeliest scores are {', '.join(pic['likeliest_scores'])}.")
        team = None
    elif pic.get("home_win_pct") is not None and pic.get("away_win_pct") is not None:
        h, d, a = pic["home_win_pct"], pic.get("draw_pct") or 0, pic["away_win_pct"]
        mine, theirs, other = (h, a, away) if side == "home" else (a, h, home)
        if side and "draw" not in low and "double chance" not in low:
            if mine >= theirs:
                out.append(f"{team} is the favourite, but by the odds {d}% of games like this end in a draw and {theirs}% in a loss.")
            else:
                out.append(f"{other} is the favourite: by the odds it wins {theirs}%, and {team} wins {mine}%.")
        else:
            out.append(f"By the odds {home} wins {h}%, {away} wins {a}%, and {d}% end in a draw.")
    if re.search(r" & | and ", low.replace((home or "-").lower(), "").replace((away or "-").lower(), "")) and not half:
        out.insert(0, "It is two bets in one, and both have to be right.")
    if team and not half:
        form = _form((stats.get(side) or {}).get("last_results_newest_last"))
        if form:
            out.append(form.replace("It won", f"{team} won"))
    return out


def _basketball(label, side, home, away, pic, stats, line):
    team, low, out = {"home": home, "away": away}.get(side), label.lower(), []
    if re.search(r"quarter|half|\b[1-4]q\b", low):
        return ["It is about one part of the game only, where a few baskets change everything."]
    got = re.match(r"(\d+) to (\d+)", pic.get("expected_score") or "")
    if re.search(r"\b(over|under)\b", low):
        n = (int(got[1 if side == "home" else 2]) if got else None) if side else pic.get("expected_total_points")
        if n is not None and line is not None:
            good = n > line if "over" in low.rsplit(":", 1)[-1] else n < line
            out.append(f"The odds expect about {n} points {'from ' + team if team else 'in this game'} and the line is {line:g}, " + ("so there is little room." if good else "so it needs more than a normal game." if "over" in low.rsplit(":", 1)[-1] else "so it needs a low scoring game."))
        avg = (stats.get(side) or {}).get("points_per_game") if side else None
        if avg:
            out.append(f"{team} scores {avg:g} a game this season.")
    elif pic.get("expected_winner"):
        who, _, by = pic["expected_winner"].partition(" team by about ")
        out.append(f"The odds expect {home if who == 'home' else away} to win by about {by}" + (f", and this bet has a line of {line:g}." if line is not None else "."))
    return out


def explain(con, rows, legs, memo=None):
    """Give each weak or badly priced row of repair() its r["because"]. Rows of games that have started get none."""
    memo = memo if memo is not None else {}
    by = {shared._key(shared._sel(l)): l for l in legs}
    for r in rows:
        r.setdefault("because", None)
        l, p = by.get(shared._key(r["sel"])), r["prob"]
        weak, dear = bool(p) and p < shared.STRONG_PICK, r.get("cost") is not None and r["cost"] > shared.KEEP
        if not l or r.get("over") or r["why"] == "the game has started" or not (weak or dear):
            continue
        out = []
        if weak:
            out.append(f"It loses {_often(1 - p)}.")
            bb, e = l.get("sport_id") == "sr:sport:2", l["event_id"]
            home, _, away = (l["match"] or "").partition(" v ")
            if e not in memo:
                sid = "sr:sport:2" if bb else "sr:sport:1"
                pic = dossier.picture(con, e, sid)
                memo[e] = (pic, dossier.build(con, home, away, sid, e, start_ms=l.get("start_ms")) if pic else {})
            pic, stats = memo[e]
            label = f'{l["market"]}: {l["pick"]}'
            line = _LINE.search(l.get("specifier") or "")
            if pic:
                side = shared._side(label, l["match"])
                if not side and re.search(r"\b(over|under)\b", label, re.I):       # the goals of one team, under a name that only says so in words
                    side = next((s for s, t in (("home", home), ("away", away)) if t and r["say"].startswith(t)), None)
                out += (_basketball if bb else _football)(label, side, home, away, pic, stats or {}, float(line[1]) if line else None)
            else:
                out.append("Its game is not fetched yet, so more is not known. Press a fix to get it.")
        if dear:
            out.append(f"Fair odds for this chance are about {1 / p:.2f}, and SportyBet pays {r['odds']:.2f}." if p and 1 / p > r["odds"] else "SportyBet keeps a big share on this kind of bet.")
        r["because"] = " ".join(out)
