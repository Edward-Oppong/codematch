"""Rollover: everything won goes on the next day's slip. The person names a start amount and either a target with a number of days, or the total odds of every
day. The program works out the odds each day needs, and the slip of the day is found and checked by the AI on that day. The first plan is practice with pretend
money, a day without a good slip is skipped, stop is the first choice after every win, and a loss ends it: nothing here ever suggests a bigger amount."""
import math
import time

from .. import store
from . import settle, target

DAYS = 30
PLANS = 3                       # plans that can run beside each other
KEY = "rollover"
LEAST = 1.10                    # no slip pays less than this
CUT, STEP = 0.985, 1.08          # what comes back of 1 on a pick of about these odds; used for the table before the real slips are known


def load(con):
    got = store.get_blob(con, KEY)
    return got[0] if got else {"plans": []}


def save(con, d):
    d["plans"] = [p for i, p in enumerate(d["plans"][::-1]) if i < 30 or p["state"] in ALIVE][::-1]
    store.put_blob(con, KEY, "meta", d)
    con.commit()


ALIVE = ("ready", "playing", "won")


def alive(d):
    return [p for p in d["plans"] if p["state"] in ALIVE]


def delete(d, p):
    """He does not want to see this plan any more. Its results stay in the count of all plans, so the record stays honest."""
    if any(s["status"] in ("won", "lost") for s in p["steps"]):
        p.update(gone=True, state="stopped" if p["state"] in ALIVE else p["state"])
        p.pop("news", None)
    else:
        d["plans"].remove(p)


def now(d, pid=None):
    """The plan with this number, or the newest one, as long as it is running."""
    return next((p for p in alive(d)[::-1] if not pid or str(p["id"]) == str(pid)), None)


def taken(d, p):
    """Games that are in an open slip of another plan: two plans on the same games would win and lose together."""
    return {c["event_id"] for q in alive(d) if q is not p and q["state"] == "playing" for c in picks(q["steps"][-1])}


def practised(d):
    """One practice plan has been played to its end, whatever the end was."""
    return any(p["practice"] and p["state"] in ("lost", "stopped", "finished") and p["steps"] for p in d["plans"])


def picks(step):
    return step.get("picks") or [step]                          # a plan of v71 had one pick a day, kept in the step itself


def chance(odds):
    """About how often a slip of these total odds wins, when every pick in it costs about 1.5 per 100."""
    return min(0.99, CUT ** max(1.0, math.log(odds) / math.log(STEP)) / odds)


def options(amount, first, last, target=None, odds=None):
    """One way for every number of days: [{days, odds, end, chance, back}]. Ways that need less than LEAST a day are left out: fewer days are enough."""
    out = []
    for n in range(max(1, first), min(last, DAYS) + 1):
        day = odds or (target / amount) ** (1 / n)
        if day < LEAST - 1e-9:
            break
        p = chance(day) ** n
        out.append({"days": n, "odds": day, "end": amount * day ** n, "chance": p, "back": 100 * p * day ** n})
    return out


def start(d, amount, days, practice, target=None, odds=None):
    p = {"id": max([int(time.time() * 1000)] + [q["id"] + 1 for q in d["plans"]]), "amount": amount, "pot": amount, "kept": 0.0, "days": max(1, min(int(days), DAYS)), "target": target, "odds": odds,
         "practice": practice or not practised(d), "state": "ready", "steps": []}
    d["plans"].append(p)
    return p


def need(p):
    """The total odds the next day needs: the plan's own, or what is still missing to the target spread over the days left."""
    left = max(1, p["days"] - len(p["steps"]))
    if p.get("target") and p["pot"]:
        return max(LEAST, ((p["target"] - p["kept"]) / p["pot"]) ** (1 / left)) if p["target"] - p["kept"] > 0 else LEAST
    return p.get("odds") or 1.2


SURE, LITTLE, OVER = (0.90, 0.80, 0.0), 0.97, 1.12        # every pick of a slip wins 9 times in 10; the slip may end this much under, and about this much over, the odds of the day
LOWEST = 1.02                                             # a pick that wins 9 times in 10 pays 1.11 at most, so the 1.10 of the other pages would leave none


def build(pool, odds, full=False):
    """(picks, strong?): a slip of two or more games, football and basketball mixed, whose picks all win at least 9 times in 10 (Eddie, 1 Jan 2027), as close to
    the odds of the day as the likeliest way allows, with as many games as that takes. full: the last day to a target, when a little under is not enough. When
    there are too few such picks: 8 times in 10, then the best bets there are, and only then one game."""
    low = max(LEAST, odds if full else odds * LITTLE)
    for least in SURE:
        part = [g for g in ([c for c in g if c["prob"] >= least] for g in pool) if g]
        got = target.best_for_odds(part, low)
        if got and len(got) < 2:
            got = target.best_with_min_legs(part, low, 2)
        if got and math.prod(c["odds"] for c in got) <= max(odds, LEAST) * OVER:
            return got, least == SURE[0]
    return target.best_for_odds(pool, low) or [], False


def track(p):
    """The plan beside what happened: [{day, plan, have, odds, status, picks}], have is all the money after that day, None while it is not decided."""
    day, have, out = p.get("odds") or (p["target"] / p["amount"]) ** (1 / p["days"]) if p.get("odds") or p.get("target") else None, p["amount"], []
    for n in range(1, p["days"] + 1):
        s = p["steps"][n - 1] if n <= len(p["steps"]) else None
        over = s and s["status"] != "open"
        if over:
            won = 0.0 if s["status"] == "lost" else math.prod(c["odds"] for c in picks(s) if c.get("status", s["status"]) == "won")
            have += s["stake"] * (won - 1)
        out.append({"day": n, "plan": p["amount"] * day ** n if day else None, "have": round(have, 2) if over else None, "odds": s["odds"] if s else None,
                    "status": s["status"] if s else None, "picks": picks(s) if s else []})
    return out


def record(d):
    """All the plans so far: slips decided and won, how many should have won by their own chance, and how the plans ended. None before the first result."""
    steps = [s for p in d["plans"] for s in p["steps"] if s["status"] in ("won", "lost")]
    ends = [p["state"] for p in d["plans"] if p["steps"]]
    return {"slips": len(steps), "won": sum(s["status"] == "won" for s in steps), "due": sum(s["prob"] for s in steps), "lost_plans": ends.count("lost"),
            "done": ends.count("finished"), "stopped": ends.count("stopped")} if steps else None


def schedule(p):
    """The days still to come: [{day, odds, stake, have, chance}], chance counted from today."""
    out, pot, c, odds = [], p["pot"], 1.0, need(p)
    for n in range(len(p["steps"]) + 1, p["days"] + 1):
        c *= chance(odds)
        out.append({"day": n, "odds": odds, "stake": pot, "have": pot * odds + p["kept"], "chance": c})
        pot *= odds
    return out


def take(p, chosen):
    """The slip of the day goes in. Only when the last one is decided and there is a day left."""
    if p["state"] != "ready" or len(p["steps"]) >= p["days"] or not chosen:
        return False
    p["steps"].append({"picks": [{**c, "status": "open"} for c in chosen], "stake": p["pot"], "odds": math.prod(c["odds"] for c in chosen),
                       "prob": math.prod(c["prob"] for c in chosen), "status": "open", "at": int(time.time())})
    p["state"] = "playing"
    return True


def undo(p, now_ms):
    """The slip of the day goes back, as long as none of its games has started."""
    if p["state"] != "playing" or min((c.get("start_ms") or 0) for c in picks(p["steps"][-1])) <= now_ms:
        return False
    p["steps"].pop()
    p["state"] = "ready"
    return True


def judge(con, p, mark=None, which=0):
    """Look at the open slip: won, lost, stake back, or not decided yet. mark: what he says about one pick that no score can settle."""
    if p["state"] != "playing":
        return False
    s, res, per = p["steps"][-1], store.results(con), store.result_periods(con)
    said = store.manual_results(con) if s.get("code") else {}          # what he said on the page of this code
    for i, c in enumerate(picks(s)):
        if c.get("status") in ("won", "lost", "void"):
            continue
        leg = {"match": c["match"], "market_id": c["sel"]["marketId"], "specifier": c["sel"].get("specifier") or "", "pick": c["odesc"], "market": c["label"].split(": ", 1)[0], "sport_id": c["sport_id"]}
        x = c["sel"]
        key = f'{x.get("eventId")}|{x.get("marketId")}|{x.get("specifier") or ""}|{x.get("outcomeId")}'
        st = mark if mark and i == which else settle.leg_status(leg, res.get(c["event_id"]), said.get((s.get("code"), key)), periods=per.get(c["event_id"]))
        c["needs_you"] = st == "manual"
        if st in ("won", "lost", "void"):
            c["status"] = st
    said = [c.get("status") for c in picks(s)]
    if "lost" in said:
        s["status"] = "lost"
        p.update(pot=0.0, state="lost")
    elif all(x in ("won", "void") for x in said):
        s["status"] = "won" if "won" in said else "void"
        p["pot"] = round(s["stake"] * math.prod(c["odds"] for c in picks(s) if c["status"] == "won"), 2)
        reached = p.get("target") and p["pot"] + p["kept"] >= p["target"] - 0.01
        p["state"] = "finished" if reached or len(p["steps"]) >= p["days"] else "won"
    else:
        return False
    return True


def go_on(p, how):
    """After a win: stop with it all, keep half and play the rest, or play everything."""
    if p["state"] != "won":
        return False
    if how == "half":
        half = round(p["pot"] / 2, 2)
        p.update(kept=round(p["kept"] + half, 2), pot=round(p["pot"] - half, 2), state="ready")
    elif how == "all":
        p["state"] = "ready"
    else:
        p["state"] = "stopped"
    return True
