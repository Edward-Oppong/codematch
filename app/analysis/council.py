"""Two supervisors that also council each other: Groq and a free OpenRouter model.

Both read the same short list the engine already priced and gated, and each chooses one numbered option or leaves
the game out. Nobody can add a pick or change a number. The steps:

  1. each supervisor reviews on its own (Groq in llm.py, the first OpenRouter model here),
  2. where they chose differently, each reads the other's choice and reason and answers again,
  3. if they now agree, that decision stands (at most medium confidence, since it took a second look),
  4. if they still disagree, a second OpenRouter model, when one is set, votes as referee (two of three win),
     otherwise the game is left out.

OpenRouter's free models are capped per account (50 requests a day, 20 a minute), so games go five to a request, answers
are kept for hours, and the app stops at DAILY_CAP requests a day. When one supervisor cannot answer, the other's
verdict stands alone and the page says so.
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
            msgs.append(f"{m} answered.")
        except CouncilError as e:
            msgs.append(f"{m}: {e}.")
    return all("answered" in x for x in msgs), " ".join(msgs)


def _ckey(game, mode, model, task="pick"):
    raw = json.dumps({"g": {k: v for k, v in game.items() if k != "id"}, "m": mode, "model": model,
                      "agent": llm._agent_stamp(), "t": task}, sort_keys=True)
    return "or:" + hashlib.sha256(raw.encode()).hexdigest()


def _cached(con, key):
    row = con.execute("SELECT body, saved_at FROM llm_cache WHERE key=?", (key,)).fetchone()
    if row and time.time() - (row["saved_at"] or 0) < CACHE_SECONDS:
        return json.loads(row["body"])
    return None


def _ask(con, cfg, model, games, mode, task, why=None):
    """{game id: verdict} from one reviewer for the games not yet answered. Stops on any trouble; the reason goes in
    the list why, so the page can name it."""
    why = why if why is not None else []
    got, todo = {}, []
    for g in games:
        c = _cached(con, _ckey(g, mode, model, task))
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
            why.append(str(e))
            if e.wait:
                store.save_settings(con, or_pause_until=time.time() + e.wait)
            break
        except ValueError:
            why.append("its answer was not in the format asked for")
            if not got:
                break                            # it can't follow the format: don't spend more of today's requests on it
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
                            (_ckey(g, mode, model, task), int(time.time()), json.dumps({"v": v})))
            except sqlite3.OperationalError:
                pass
        try:
            con.commit()
        except sqlite3.OperationalError:
            pass
    if todo and not got and not why:
        why.append("its answers did not fit the options it was given")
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


CROSS_NOTE = ("A second supervisor reviewed these same games on its own and chose differently. For each game you are "
              "shown their choice (an option number, or null for leave out) and their reason. Read it, weigh it on the "
              "evidence only, and give your own final answer in the same JSON format. Keep your choice if it still "
              "holds and switch only if their reason is better. Never switch just to agree.")


def _show(v):
    """A verdict as the other supervisor sees it: a 1-based option number or null, and the reason."""
    return {"option": (v["choice"] + 1) if v.get("choice") is not None else None, "reason": str(v.get("reason") or "")[:200]}


def _parse(reply, chunk, mode):
    listed = reply.get("games") if isinstance(reply, dict) else reply
    by_id = {str(x.get("id")): x for x in (listed if isinstance(listed, list) else []) if isinstance(x, dict)}
    out = {}
    for g in chunk:
        v = llm._clean(by_id.get(str(g["id"])), len(g["options"]))
        v = llm._trust_rules(v, g, mode) if v else None
        if v is not None:
            out[g["id"]] = v
    return out


def _cross_messages(chunk, others, mode, task):
    numbered = [{**g, "options": [{"option": n + 1, **o} for n, o in enumerate(g["options"])],
                 "other_supervisor": _show(others[g["id"]])} for g in chunk]
    return [{"role": "system", "content": llm.system_prompt(task) + "\n\n" + CROSS_NOTE},
            {"role": "user", "content": json.dumps({"mode": mode, "games": numbered}, ensure_ascii=False)}]


def _cross_openrouter(con, cfg, model, games, others, mode, task):
    """The OpenRouter supervisor's second answer for games where it and Groq differed."""
    got = {}
    for i in range(0, len(games), BATCH):
        if left_today(con) <= 0 or _paused(con):
            break
        chunk = games[i:i + BATCH]
        _spend(con)
        try:
            reply = llm._json_from(_call(cfg, model, _cross_messages(chunk, others, mode, task)))
        except CouncilError as e:
            if e.wait:
                store.save_settings(con, or_pause_until=time.time() + e.wait)
            break
        except ValueError:
            continue
        got.update(_parse(reply, chunk, mode))
    return got


def _cross_groq(con, games, others, mode, task):
    """Groq's second answer for games where it and the OpenRouter supervisor differed."""
    gcfg = llm.config(con)
    got = {}
    if not gcfg.get("key"):
        return got
    for i in range(0, len(games), BATCH):
        chunk = games[i:i + BATCH]
        try:
            reply = json.loads(llm._call(gcfg, _cross_messages(chunk, others, mode, task)))
        except llm.LLMError as e:
            if e.wait:
                llm._pause(con, e.wait)
            break
        except ValueError:
            continue
        got.update(_parse(reply, chunk, mode))
    return got


_LOWER = {"high": "medium"}


def _short(model):
    return model.split("/")[-1].replace(":free", "")


def alone(con, games, mode, task="pick"):
    """{game id: verdict} from the OpenRouter supervisors when Groq can't answer. Each says who decided it."""
    cfg, out = config(con), {}
    for model in cfg["models"]:
        left = [g for g in games if g["id"] not in out]
        if not left:
            break
        try:
            got = _ask(con, cfg, model, left, mode, task)
        except Exception:
            logging.getLogger("codematch").exception("%s could not review alone", model)
            continue
        out.update({i: {**v, "by": _short(model)} for i, v in got.items()})
    return out


def apply(con, games, mode, verdicts, task="pick"):
    """Groq's verdicts after the OpenRouter supervisor has reviewed, and both have read each other where they
    differed. Games the second supervisor cannot judge keep Groq's verdict. Returns (verdicts, note)."""
    cfg = config(con)
    if not (active(con) and verdicts and games):
        return verdicts, None
    by_game = {g["id"]: g for g in games if g["id"] in verdicts}
    main = cfg["models"][0]
    referee = cfg["models"][1] if len(cfg["models"]) > 1 else None
    name = _short(main)
    aid = activity.start(con, "council", f"Two supervisors, Groq and {name}, on {len(by_game)} games", mode)
    log = logging.getLogger("codematch")
    a = {gid: verdicts[gid] for gid in by_game}
    b, trouble = {}, []
    for model in [main] + ([referee] if referee else []):       # if the second supervisor can't answer, the referee stands in
        why = []
        try:
            b = _ask(con, cfg, model, list(by_game.values()), mode, task, why)
        except Exception:
            log.exception("Second supervisor %s failed", model)
            why.append("something went wrong in the app")
        if b:
            if model != main:
                main, referee, name = model, None, _short(model)
            break
        trouble.append(f"{_short(model)}: {why[0] if why else 'no answer'}")
        if _paused(con) or left_today(con) <= 0:
            break
    # step 2: where they differ, each reads the other and answers again
    differ = [gid for gid in by_game if gid in b and b[gid]["choice"] != a[gid]["choice"]]
    a2, b2 = {}, {}
    if differ:
        gl = [by_game[g] for g in differ]
        try:
            a2 = _cross_groq(con, gl, {g: b[g] for g in differ}, mode, task)
        except Exception:
            log.exception("Groq's second look failed")
        try:
            b2 = _cross_openrouter(con, cfg, main, gl, {g: a[g] for g in differ}, mode, task)
        except Exception:
            log.exception("Second look by %s failed", main)
    final = {}                                  # gid -> (verdict a, verdict b) after the second look
    for gid in differ:
        final[gid] = (a2.get(gid, a[gid]), b2.get(gid, b[gid]))
    # step 4: a referee for the games they still disagree on
    still = [gid for gid, (fa, fb) in final.items() if fa["choice"] != fb["choice"]]
    ref = {}
    if still and referee:
        try:
            ref = _ask(con, cfg, referee, [by_game[g] for g in still], mode, task)
        except Exception:
            log.exception("Referee %s failed", referee)
    out, changed, agreed_first, agreed_after, left_out = dict(verdicts), 0, 0, 0, 0
    for gid in by_game:
        if gid not in b:
            continue                                 # only Groq answered: nothing to compare
        va, vb = a[gid], b[gid]
        if gid not in final:                         # they agreed on their own
            agreed_first += 1
            if va["choice"] is not None:
                out[gid] = {**va, "reason": f"Groq and {name} agreed. {va['reason']}"[:200]}
            continue
        fa, fb = final[gid]
        if fa["choice"] == fb["choice"]:
            agreed_after += 1
            if fa["choice"] is None:
                out[gid] = {"choice": None, "confidence": "medium",
                            "reason": f"Groq and {name} disagreed, then both chose to leave it out."}
            else:
                out[gid] = {**fa, "confidence": _LOWER.get(fa.get("confidence"), fa.get("confidence", "medium")),
                            "reason": f"Groq and {name} disagreed, then agreed after reading each other. {fa['reason']}"[:200]}
        else:
            votes = [fa["choice"], fb["choice"]] + ([ref[gid]["choice"]] if gid in ref else [])
            choice, k, n, agreed = decide(votes)
            if choice is not None and n == 3:
                first = next(v for v in (fa, fb, ref[gid]) if v["choice"] == choice)
                out[gid] = {**first, "confidence": _LOWER.get(first.get("confidence"), first.get("confidence", "medium")),
                            "reason": f"The supervisors disagreed; {k} of {n} agreed with the referee. {first['reason']}"[:200]}
            else:
                left_out += 1
                why = ("Most of the supervisors chose to leave this game out." if agreed and n == 3 else
                       f"Groq and {name} still disagree after reading each other, so the game is left out.")
                out[gid] = {"choice": None, "confidence": "medium", "reason": why}
        if out[gid]["choice"] != va["choice"]:
            changed += 1
    for gid in by_game:
        if gid in b:
            out[gid] = {**out[gid], "by": f"Groq and {name}"}
    left = left_today(con)
    note = None
    if by_game and not b:
        note = ("The second supervisor's free limit is used up for now, so Groq alone decided." if _paused(con) or left <= 0
                else f"The second supervisor did not answer ({'; '.join(trouble)}), so Groq alone decided. "
                     "If this keeps happening, choose another model in Settings.")
        activity.finish(con, aid, "error", note)
        return out, note
    if trouble:
        note = f"{trouble[0]}, so {name} stood in."
    elif _paused(con) or left <= 0:
        note = "The second supervisor's free limit is used up for now, so Groq alone decided the rest."
    activity.finish(con, aid, "done", f"{agreed_first} agreed at once, {agreed_after} after reading each other, "
                    f"{left_out} still split. {changed} decisions changed. {left} free requests left today."
                    + (f" {note}" if note else ""))
    return out, note
