"""Rollover: a small plan where everything won goes on the next pick. At most DAYS steps, practice with pretend money first, one pick a day, no pick no step,
and after every win the person is asked whether to stop. After a loss it is over, and nothing here ever suggests a bigger amount (Eddie, 31 Dec 2026)."""
import time

from .. import store
from . import settle

DAYS = 7
KEY = "rollover"
TYPICAL = (1.20, 0.80)          # odds and chance used for the table when no pick is known yet


def load(con):
    got = store.get_blob(con, KEY)
    return got[0] if got else {"plans": []}


def save(con, d):
    d["plans"] = d["plans"][-30:]
    store.put_blob(con, KEY, "meta", d)
    con.commit()


def now(d):
    return next((p for p in d["plans"][::-1] if p["state"] in ("ready", "playing", "won")), None)


def practised(d):
    """One practice plan has been played to its end, whatever the end was."""
    return any(p["practice"] and p["state"] in ("lost", "stopped", "finished") and p["steps"] for p in d["plans"])


def table(amount, odds=None, prob=None, days=DAYS):
    odds, prob = odds or TYPICAL[0], prob or TYPICAL[1]
    return [{"day": n, "have": amount * odds ** n, "chance": prob ** n, "back": 100 * (odds * prob) ** n} for n in range(1, days + 1)]


def start(d, amount, days, practice):
    p = {"id": int(time.time() * 1000), "amount": amount, "pot": amount, "kept": 0.0, "days": max(1, min(int(days), DAYS)), "practice": practice or not practised(d), "state": "ready", "steps": []}
    d["plans"].append(p)
    return p


def take(p, pick):
    """The pick of today goes in. Only when the last one is decided and there is a step left."""
    if p["state"] != "ready" or len(p["steps"]) >= p["days"]:
        return False
    p["steps"].append({**pick, "stake": p["pot"], "status": "open"})
    p["state"] = "playing"
    return True


def judge(con, p, mark=None):
    """Look at the open pick: won, lost, stake back, or not decided yet."""
    if p["state"] != "playing":
        return False
    s = p["steps"][-1]
    leg = {"match": s["match"], "market_id": s["sel"]["marketId"], "specifier": s["sel"].get("specifier") or "", "pick": s["odesc"], "market": s["label"].split(": ", 1)[0], "sport_id": s["sport_id"]}
    st = mark or settle.leg_status(leg, store.results(con).get(s["event_id"]), periods=store.result_periods(con).get(s["event_id"]))
    if st not in ("won", "lost", "void"):
        s["needs_you"] = st == "manual"
        return False
    s["status"] = st
    if st == "lost":
        p.update(pot=0.0, state="lost")
    else:
        p["pot"] = round(s["stake"] * (s["odds"] if st == "won" else 1), 2)
        p["state"] = "finished" if len(p["steps"]) >= p["days"] else "won"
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
