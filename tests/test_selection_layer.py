"""Layer 6 (selection): the band for Safer, the best price on identical bets, and the odds search against brute force."""
import itertools
import math
import random

from app.analysis import disguise, target, today


def _c(prob, adjusted, odds=1.3, score=0.1):
    return {"prob": prob, "adjusted": adjusted, "odds": odds, "score": score, "label": f"{prob}-{adjusted}"}


def test_safer_needs_both_the_posted_and_the_adjusted_chance_to_clear_70():
    assert today.choose([_c(0.72, 0.66)], "safe") is None            # the engine thinks 66%, so it is not a Safer pick
    assert today.choose([_c(0.72, 0.71)], "safe") is not None
    assert today.choose([_c(0.69, 0.75)], "safe") is None            # SportyBet's own chance is under 70%
    assert [c["label"] for c in today.shortlist([_c(0.72, 0.66), _c(0.74, 0.73)], "safe")] == ["0.74-0.73"]


def test_the_same_bet_twice_keeps_the_better_price_in_either_mode():
    same = {"win": 5, "push": 0, "family": "goals"}
    a = {"info": dict(same), "prob": 0.60, "ret": 0.95, "odds": 1.55}
    b = {"info": dict(same), "prob": 0.61, "ret": 0.96, "odds": 1.50}    # a tiny bit more likely, much lower price
    assert disguise._pick_one([a, b], "safe") is a and disguise._pick_one([a, b], "pays") is a


def test_odds_search_matches_brute_force():
    random.seed(11)
    for _ in range(120):
        games = []
        for g in range(random.randint(2, 4)):
            cs = []
            for _ in range(random.randint(2, 4)):
                o = round(random.uniform(1.05, 3.5), 2)
                p = min(0.97, max(0.05, (1 / o) * random.uniform(0.88, 0.99)))
                cs.append({"odds": o, "prob": p, "ret": o * p})
            games.append(cs)
        goal = random.uniform(1.5, 6.0)
        best = max((math.prod(c["prob"] for c in sel) for combo in itertools.product(*[[None] + g for g in games])
                    for sel in [[c for c in combo if c]] if sel and math.prod(c["odds"] for c in sel) >= goal * 1.002),
                   default=None)
        got = target.best_for_odds(games, goal)
        if best is None:
            continue
        assert got, "a reachable target was reported as unreachable"
        tot = target.totals(got)
        assert tot["odds"] >= goal * 0.995 and tot["prob"] >= best * 0.97


def test_the_same_bet_under_two_names_is_offered_once_at_the_best_price(app, arsenal):
    """Groq answered 'Both options identical; choose first': copies of one bet must never reach the choice."""
    import time
    from app import store
    from app.analysis import reasoning, today
    from app.db import connect
    from conftest import future
    con = connect(app.config["DB_PATH"])
    store.save_event(con, future(arsenal, 20))
    store.save_settings(con, stats_first=False)
    now = int(time.time() * 1000)
    [(_, cands)] = today.games_with_candidates(con, "fb", now, now + 3 * 86400000)
    bets = []
    for c in cands:
        info = reasoning._mask_obj(c["label"], c)
        bets.append((info["win"], info["push"]))
    assert len(cands) > 40 and len(set(bets)) == len(bets)
    a = {"label": "x", "odds": 1.30, "_bet": (3, 0)}
    b = {"label": "y", "odds": 1.36, "_bet": (3, 0)}
    c = {"label": "z", "odds": 1.30, "_bet": None}
    d = {"label": "w", "odds": 1.30, "_bet": None}
    assert [p["label"] for p in today.one_of_each_bet([a, b, c, d])] == ["y", "z", "w"]
