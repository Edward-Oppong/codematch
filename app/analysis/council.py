"""A council of reviewers: Groq plus up to two free OpenRouter models.

Groq reviews every game first (see llm.py). Each OpenRouter reviewer then reads the same short list the engine already
priced and gated, and also chooses one numbered option or leaves the game out. Nobody can add a pick or change a number.
The reviewers vote:

  a choice backed by most of the reviewers that answered goes through,
  no majority, or a majority for leaving the game out, means the game is left out.

OpenRouter's free models are capped per account (50 requests a day, 20 a minute), so games go five to a request, answers
are kept for hours, and the app stops at DAILY_CAP requests a day. When a reviewer cannot answer, the others decide.
"""
import hashlib
import json
import logging
import os
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .. import store
from . import activity, llm

URL = "https://openrouter.ai/api/v1/chat/completions"
MODELS_URL = "https://openrouter.ai/api/v1/models"
DAILY_CAP = 45                 # the free account allows 50 a day; failed requests count too, so keep some room
MAX_REVIEWERS = 2
BATCH = 5
TIMEOUT = 70
CACHE_SECONDS = 6 * 3600


class CouncilError(Exception):
    def __init__(self, msg, wait=None):
        super().__init__(msg)
        self.wait = wait


def config(con):
    s = store.settings(con) or {}
    key = (os.environ.get("OPENROUTER_API_KEY") or s.get("or_key") or "").strip()
    models = [m.strip() for m in str(s.get("or_models") or "").split(",") if m.strip()][:MAX_REVIEWERS]
    return {"key": key, "models": models, "on": bool(s.get("council_on", True)),
            "from_env": bool(os.environ.get("OPENROUTER_API_KEY"))}


def active(con):
    c = config(con)
    return bool(c["key"] and c["models"] and c["on"])


def _day_key():
    return "or_day:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")


def used_today(con):
    r = store.get_blob(con, _day_key())
    return int(r[0].get("n", 0)) if r else 0


def _spend(con):
    store.put_blob(con, _day_key(), "meta", {"n": used_today(con) + 1})


def left_today(con):
    return max(0, DAILY_CAP - used_today(con))


def _paused(con):
    try:
        t = float((store.settings(con) or {}).get("or_pause_until") or 0)
    except (TypeError, ValueError):
        t = 0.0
    return t if t > time.time() else 0.0


def _call(cfg, model, messages):
    payload = {"model": model, "messages": messages, "temperature": 0, "max_tokens": 1800}
    req = urllib.request.Request(URL, data=json.dumps(payload).encode(), method="POST", headers={
        "Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json", "User-Agent": "CodeMatch/1.0",
        "HTTP-Referer": "http://localhost", "X-Title": "CodeMatch"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"] or ""
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise CouncilError("OpenRouter's free limit is used up for now", wait=300)
        raise CouncilError({401: "the OpenRouter key was refused", 402: "the OpenRouter balance is below zero",
                            403: "the OpenRouter key was refused", 404: f"{model} was not found"
                            }.get(e.code, f"OpenRouter answered with error {e.code}"))
    except (urllib.error.URLError, TimeoutError, OSError):
        raise CouncilError("OpenRouter could not be reached")
    except (KeyError, IndexError, ValueError, TypeError):
        raise CouncilError("OpenRouter's reply could not be read")


def list_models(con):
    """(models, message): the free chat models OpenRouter lists right now, biggest context first."""
    req = urllib.request.Request(MODELS_URL, headers={"User-Agent": "CodeMatch/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            rows = json.loads(r.read().decode("utf-8"))["data"]
    except (urllib.error.URLError, TimeoutError, OSError):
        return [], "OpenRouter could not be reached"
    except (KeyError, ValueError, TypeError):
        return [], "OpenRouter's reply could not be read"
    out = []
    for m in rows if isinstance(rows, list) else []:
        mid = str((m or {}).get("id") or "")
        pr = (m or {}).get("pricing") or {}
        free = mid.endswith(":free") or (str(pr.get("prompt")) == "0" and str(pr.get("completion")) == "0")
        text_out = "text" in ((m.get("architecture") or {}).get("output_modalities") or ["text"])
        if mid and free and text_out and not any(w in mid.lower() for w in ("embed", "whisper", "tts", "image")):
            out.append({"id": mid, "context": m.get("context_length")})
    return sorted(out, key=lambda m: -(m["context"] or 0)), None


def test_connection(con):
    cfg = config(con)
    if not cfg["key"]:
        return False, "No OpenRouter key saved yet."
    if not cfg["models"]:
        return False, "Choose at least one reviewer model first."
    msgs = []
    for m in cfg["models"]:
        try:
            _call(cfg, m, [{"role": "user", "content": 'Reply with JSON only: {"ok": true}'}])
            msgs.append(f"{m} answered.")
        except CouncilError as e:
            msgs.append(f"{m}: {e}.")
    return all("answered" in x for x in msgs), " ".join(msgs)


def _ckey(game, mode, model):
    raw = json.dumps({"g": {k: v for k, v in game.items() if k != "id"}, "m": mode, "model": model,
                      "agent": llm._agent_stamp()}, sort_keys=True)
    return "or:" + hashlib.sha256(raw.encode()).hexdigest()


def _cached(con, key):
    row = con.execute("SELECT body, saved_at FROM llm_cache WHERE key=?", (key,)).fetchone()
    if row and time.time() - (row["saved_at"] or 0) < CACHE_SECONDS:
        return json.loads(row["body"])
    return None


def _ask(con, cfg, model, games, mode, task):
    """{game id: verdict} from one reviewer for the games not yet answered. Stops quietly on any trouble."""
    got, todo = {}, []
    for g in games:
        c = _cached(con, _ckey(g, mode, model))
        if c is not None:
            got[g["id"]] = c["v"]
        else:
            todo.append(g)
    for i in range(0, len(todo), BATCH):
        if left_today(con) <= 0 or _paused(con):
            break
        chunk = todo[i:i + BATCH]
        numbered = [{**g, "options": [{"option": n + 1, **o} for n, o in enumerate(g["options"])]} for g in chunk]
        msg = [{"role": "system", "content": llm.system_prompt(task)},
               {"role": "user", "content": json.dumps({"mode": mode, "games": numbered}, ensure_ascii=False)}]
        _spend(con)
        try:
            reply = llm._json_from(_call(cfg, model, msg))
        except CouncilError as e:
            if e.wait:
                store.save_settings(con, or_pause_until=time.time() + e.wait)
            break
        except ValueError:
            continue
        listed = reply.get("games") if isinstance(reply, dict) else reply
        by_id = {str(x.get("id")): x for x in (listed if isinstance(listed, list) else []) if isinstance(x, dict)}
        for g in chunk:
            v = llm._clean(by_id.get(str(g["id"])), len(g["options"]))
            v = llm._trust_rules(v, g, mode) if v else None
            if v is None:
                continue
            got[g["id"]] = v
            try:
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)",
                            (_ckey(g, mode, model), int(time.time()), json.dumps({"v": v})))
            except sqlite3.OperationalError:
                pass
        try:
            con.commit()
        except sqlite3.OperationalError:
            pass
    return got


def decide(votes):
    """votes: [choice index or None] from the reviewers that answered. (choice, n_for, n_total, agreed).
    A choice needs more than half of the answers. Anything else leaves the game out."""
    n = len(votes)
    if n == 0:
        return None, 0, 0, False
    best, count = None, 0
    for c in set(votes):
        k = votes.count(c)
        if k > count:
            best, count = c, k
    if count * 2 > n and best is not None:
        return best, count, n, True
    if count * 2 > n and best is None:
        return None, count, n, True          # most want it left out
    return None, count, n, False             # no majority: the reviewers disagree


def apply(con, games, mode, verdicts, task="pick"):
    """Groq's verdicts after the other reviewers have voted. Games the council cannot judge keep Groq's verdict."""
    cfg = config(con)
    if not (active(con) and verdicts and games):
        return verdicts, None
    note = None
    by_game = {g["id"]: g for g in games if g["id"] in verdicts}
    aid = activity.start(con, "council", f"Council: {len(cfg['models'])} more reviewers on {len(by_game)} games", mode)
    answers = {gid: [verdicts[gid]] for gid in by_game}
    for model in cfg["models"]:
        try:
            for gid, v in _ask(con, cfg, model, list(by_game.values()), mode, task).items():
                answers[gid].append(v)
        except Exception:
            logging.getLogger("codematch").exception("Council reviewer %s failed", model)
    out, changed = dict(verdicts), 0
    for gid, vs in answers.items():
        if len(vs) < 2:
            continue                                 # only Groq answered: nothing to compare
        choice, k, n, agreed = decide([v["choice"] for v in vs])
        base = verdicts[gid]
        if choice is not None:
            first = next(v for v in vs if v["choice"] == choice)
            out[gid] = {**first, "reason": f"{k} of {n} reviewers agreed. {first['reason']}"[:200]}
        else:
            why = ("The reviewers disagreed, so the game is left out." if not agreed
                   else f"{k} of {n} reviewers chose to leave this game out.")
            out[gid] = {"choice": None, "confidence": "medium", "reason": why}
        if out[gid]["choice"] != base["choice"]:
            changed += 1
    left = left_today(con)
    if _paused(con):
        note = "The extra reviewers' free limit is used up for now, so Groq alone decided the rest."
    elif left <= 0:
        note = "The extra reviewers' free daily limit is used up, so Groq alone decided the rest."
    activity.finish(con, aid, "done", f"{changed} decisions changed by the vote. {left} free requests left today."
                    + (f" {note}" if note else ""))
    return out, note
