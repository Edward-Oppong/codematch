"""The stand in: a free OpenRouter model that decides when Groq cannot, at its limit or when it does not answer.

One AI decides each game. This one reads the same sheet and the same instructions, and its answers go through the same checker. A second model
can be named for when the first does not answer. OpenRouter's free models are capped per account (50 requests a day, 20 a minute), so games
go a few to a request, answers are kept for hours, and the app stops at DAILY_CAP requests a day.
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
TIMEOUT = 90
MAX_TOKENS = 8000              # many free models think before they answer, and the thinking counts; 1800 left no room to answer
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


GIVE_UP = 2                    # a model that answered this often without deciding a game rests until tomorrow, or until "Save and test"


def _bad_key(model):
    return f"or_bad:{datetime.now(timezone.utc):%Y-%m-%d}:{model}"


def _useless(con, model):
    return (store.get_blob(con, _bad_key(model)) or [{}])[0].get("n", 0) >= GIVE_UP


def _mark(con, model, helped):
    n = 0 if helped else (store.get_blob(con, _bad_key(model)) or [{}])[0].get("n", 0) + 1
    try:
        store.put_blob(con, _bad_key(model), "meta", {"n": n})
    except sqlite3.OperationalError:
        pass


def _call(cfg, model, messages):
    payload = {"model": model, "messages": messages, "temperature": 0, "max_tokens": MAX_TOKENS}
    req = urllib.request.Request(URL, data=json.dumps(payload).encode(), method="POST", headers={
        "Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json", "User-Agent": "CodeMatch/1.0",
        "HTTP-Referer": "http://localhost", "X-Title": "CodeMatch"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("error") and not data.get("choices"):   # a refusal sent as a normal answer
            code = (data["error"] or {}).get("code") if isinstance(data["error"], dict) else None
            raise CouncilError("it is busy or its free limit is used up" if code == 429 else f"OpenRouter answered with error {code}",
                               wait=300 if code == 429 else None)
        text = data["choices"][0]["message"].get("content") or ""
        if not text.strip():
            raise CouncilError("it sent back an empty answer")
        return text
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
            _mark(con, m, True)
            msgs.append(f"{m} answered.")
        except CouncilError as e:
            msgs.append(f"{m}: {e}.")
    return all("answered" in x for x in msgs), " ".join(msgs)


def _ckey(game, mode, model, task="pick"):
    raw = json.dumps({"g": {k: v for k, v in game.items() if k not in ("id", "slot")}, "m": mode, "model": model,
                      "agent": llm._agent_stamp(), "t": task}, sort_keys=True)
    return "or:" + hashlib.sha256(raw.encode()).hexdigest()


def _cached(con, key):
    row = con.execute("SELECT body, saved_at FROM llm_cache WHERE key=?", (key,)).fetchone()
    if row and time.time() - (row["saved_at"] or 0) < CACHE_SECONDS:
        return json.loads(row["body"])
    return None


def _ask(con, cfg, model, games, mode, task, why=None):
    """{game id: verdict} from one model for the games not yet answered. Stops on any trouble; the reason goes in
    the list why, so the page can name it."""
    why = why if why is not None else []
    got, todo = {}, []
    llm._ensure(con)
    for g in games:
        c = _cached(con, _ckey(g, mode, model, task))
        if c is not None:
            if c["v"] is not None:
                got[g["id"]] = c["v"]
        else:
            todo.append(g)
    if todo and _useless(con, model):
        why.append("its answers could not be used today, so it is left alone until tomorrow. Choose another model in Settings")
        return got
    for i in range(0, len(todo), BATCH):
        if left_today(con) <= 0 or _paused(con):
            break
        chunk = todo[i:i + BATCH]
        msg = llm.messages(chunk, mode, task)
        _spend(con)
        try:
            reply = llm._json_from(_call(cfg, model, msg))
        except CouncilError as e:
            llm.tally(con, "standin")
            why.append(str(e))
            if not e.wait:
                _mark(con, model, False)
            if e.wait:
                store.save_settings(con, or_pause_until=time.time() + e.wait)
            break
        except ValueError:
            llm.tally(con, "standin")
            _mark(con, model, False)
            why.append("its answer was not in the format asked for")
            break                                # it can't follow the format: don't spend more of today's requests on it
        listed = reply.get("games") if isinstance(reply, dict) else reply
        by_id = {str(x.get("id")): x for x in (listed if isinstance(listed, list) else []) if isinstance(x, dict)}
        n = 0
        for g in chunk:
            raw = llm.read_answer(by_id.get(str(g["id"])), g, task)
            if raw is None:
                continue
            v = llm.settle(raw, g, mode, task)
            if v is not None:
                got[g["id"]] = v
                n += 1
            try:                                 # a refused answer is kept too: the same question would get it again
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)",
                            (_ckey(g, mode, model, task), int(time.time()), json.dumps({"v": v})))
                if v is not None:
                    llm._log(con, g, mode, model, v, None, task)
            except sqlite3.OperationalError:
                pass
        try:
            con.commit()
        except sqlite3.OperationalError:
            pass
        llm.tally(con, "standin", 0, n)
        _mark(con, model, n > 0)
        if not n:
            break
    if todo and not got and not why:
        why.append("its answers did not fit the options it was given")
    return got


def _short(model):
    return model.split("/")[-1].replace(":free", "")


def alone(con, games, mode, task="pick", why=None):
    """{game id: verdict} from the OpenRouter models when Groq can't answer. Each says who decided it. What went wrong goes in the list why."""
    cfg, out, why = config(con), {}, why if why is not None else []
    if left_today(con) <= 0:
        why.append(f"the stand in has used its {DAILY_CAP} requests for today")
        return out
    aid = activity.start(con, "council", f"Stand in deciding {len(games)} game{'s' if len(games) != 1 else ''}", activity.WHAT.get(task, ""), activity.looking(games))
    for model in cfg["models"]:
        left = [g for g in games if g["id"] not in out]
        if not left:
            break
        said = []
        try:
            got = _ask(con, cfg, model, left, mode, task, said)
        except Exception:
            logging.getLogger("codematch").exception("%s could not review alone", model)
            got = {}
            said.append("it stopped on an error")
        why += [f"{_short(model)}: {x}" for x in said]
        out.update({i: {**v, "by": _short(model)} for i, v in got.items()})
    activity.finish(con, aid, "done" if out else "error", f"{len(out)} decided" + (f". {'; '.join(why)}" if why else ""), activity.decided(games, out))
    return out
