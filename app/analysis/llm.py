"""Groq as the judge in the Selection layer.

The engine has already priced, checked and gated every pick. For each game it hands Groq a short list of the picks
that are still in the running, with the numbers and the plain reasons, and Groq says which one to take, or to leave
the game out. Groq only chooses between what it is given. It cannot add a pick, change a number or see anything the
engine did not send. Any failure (no key, no network, a limit, a bad reply) means the built-in rules decide, as before.
"""
import functools
import hashlib
import json
import sqlite3
import logging
import os
import pathlib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request

from .. import store
from . import activity

URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "llama-3.3-70b-versatile"
RESEARCH_MODEL = "groq/compound-mini"      # Groq's model with built in web search
CACHE_SECONDS = 6 * 3600       # the same facts get the same answer, so reloading a page costs nothing
BATCH = 5                      # games per request; small enough for a free account's tokens per minute
TIMEOUT = 25
RESEARCH_TIMEOUT = 45
RESEARCH_BUDGET_S = 50          # most time one page load may spend on web research
RESEARCH_MAX = 8                # most games researched per page load; the rest wait for the next load
RESEARCH_SECONDS = 12 * 3600
NOTE_TYPES = {"injury", "suspension", "lineup", "rotation", "form", "motivation", "weather", "other"}
MAX_REASON = 160

AGENT_DIR = pathlib.Path(__file__).resolve().parent.parent / "agent"
_ORDER_START = ("ROLE.md", "BOUNDARIES.md", "DECISION_PROCESS.md", "MARKETS.md")
_ORDER_END = ("RESEARCH.md", "OUTPUT.md")
_FALLBACK = ("You review sports picks. Choose one numbered option per game or none, using only the facts sent. "
             'Reply with JSON only: {"games": [{"id": "<id>", "choice": <number or null>, "reason": "<one sentence>", '
             '"confidence": "high" | "medium" | "low"}]}')


def _read(name):
    try:
        return (AGENT_DIR / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def system_prompt(task="pick", research=False):
    """The instructions Groq reads, built from the markdown files in app/agent. Missing files are skipped, and
    if none can be read a short built-in prompt is used, so the app never fails because of a file."""
    parts = [_read(n) for n in _ORDER_START]
    try:
        parts += [p.read_text(encoding="utf-8").strip() for p in sorted((AGENT_DIR / "skills").glob("*.md"))]
    except OSError:
        pass
    parts += [_read(n) for n in _ORDER_END]
    text = "\n\n".join(p for p in parts if p)
    if not text:
        return _FALLBACK
    if task == "slip":
        text += ("\n\nTask: this is a slip review. Each game has exactly one option, the pick already on the slip. "
                 "Choose 1 to keep it, or null to flag it, and only for a concrete warning in the data.")
    if task == "audit":
        text += ("\n\nTask: this is an audit of a pulled booking code. Each game has the pick already in the code as option 1 and, "
                 "where the program found one, a safer swap as option 2. Choose 1 to keep the pick, 2 to take the swap, or null "
                 "to leave the game out. Take the swap only when it is clearly more likely to win and still pays a fair price.")
    return text


class LLMError(Exception):
    def __init__(self, msg="", wait=None):
        super().__init__(msg)
        self.wait = wait                  # seconds Groq asked us to wait, when the free limit was hit


_LOCKS = {}                               # one request at a time per model, so reviews do not compete for the same tokens
_LOCKS_GUARD = threading.Lock()
_BUDGET = {}                              # model -> (tokens left this minute, when that count is refreshed), from Groq's headers


def _lock_for(model):
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(model, threading.Lock())


def _seconds(text):
    """'7m12.5s', '1.2s', '350ms' or '30' as seconds; None if unreadable."""
    m = re.fullmatch(r"\s*(?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?(?:([\d.]+)ms)?\s*", str(text or ""))
    if m and any(m.groups()):
        h, mi, s, ms = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0) + float(ms or 0) / 1000
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _pause_until(con, key="groq_pause_until"):
    try:
        return float(store.settings(con).get(key) or 0)
    except (sqlite3.OperationalError, TypeError, ValueError):
        return 0.0


def _pause(con, seconds, key="groq_pause_until"):
    """Remember that Groq's free limit is used up, so no page or background job keeps knocking on it."""
    try:
        values = {key: time.time() + min(max(float(seconds or 60), 20), 6 * 3600)}
        if key == "groq_pause_until":
            values["groq_retry_pending"] = True          # games left unreviewed are reviewed once the rest is over
        store.save_settings(con, **values)
    except sqlite3.OperationalError:
        pass


def paused_until(con):
    """Epoch seconds until which Groq is left alone (0 when it is not paused)."""
    t = _pause_until(con)
    return t if t > time.time() else 0.0


def _paused_note(con, key="groq_pause_until"):
    t = _pause_until(con, key)
    if t <= time.time():
        return None
    return f"Groq's free limit is used up until about {time.strftime('%H:%M', time.localtime(t))}, so the built-in rules chose."


def config(con):
    s = store.settings(con) or {}
    key = (os.environ.get("GROQ_API_KEY") or s.get("groq_key") or "").strip()
    return {"key": key, "model": (s.get("groq_model") or DEFAULT_MODEL).strip(),
            "on": bool(s.get("groq_on", True)), "from_env": bool(os.environ.get("GROQ_API_KEY")),
            "research": bool(s.get("groq_research", True)),
            "strict": bool(s.get("groq_strict", True)),
            "research_model": (s.get("groq_research_model") or RESEARCH_MODEL).strip()}


def active(con):
    c = config(con)
    return bool(c["key"] and c["on"])


def _ensure(con):
    con.execute("CREATE TABLE IF NOT EXISTS llm_cache(key TEXT PRIMARY KEY, saved_at INTEGER, body TEXT)")


def _call(cfg, messages, timeout=TIMEOUT, json_mode=True, model=None):
    """One request to Groq; the reply text. Raises LLMError with a short reason a person can read."""
    payload = {"model": model or cfg["model"], "messages": messages, "temperature": 0, "max_tokens": 1800}
    if json_mode:                       # the web search models do not take a JSON mode, so those replies are parsed below
        payload["response_format"] = {"type": "json_object"}
    body = json.dumps(payload).encode()
    used = payload["model"]
    need = len(body) // 3 + payload["max_tokens"] // 2          # a rough count of the tokens this request will use
    with _lock_for(used):
        left, resets = _BUDGET.get(used, (None, 0))
        if left is not None and left < need and resets > time.time():
            wait = resets - time.time()
            if wait > 20:                                        # too long to wait on a page load
                raise LLMError("Groq's free limit is used up for now", wait=wait)
            time.sleep(wait + 0.5)
        req = urllib.request.Request(URL, data=body, method="POST", headers={
            "Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json", "User-Agent": "CodeMatch/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                hdr = getattr(r, "headers", None)
                if hdr is not None:
                    rem, reset = hdr.get("x-ratelimit-remaining-tokens"), _seconds(hdr.get("x-ratelimit-reset-tokens"))
                    if rem is not None and str(rem).isdigit() and reset is not None:
                        _BUDGET[used] = (int(rem), time.time() + reset)
                data = json.loads(r.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            if e.code == 429:
                h = getattr(e, "headers", None) or {}
                wait = _seconds(h.get("retry-after")) if hasattr(h, "get") else None
                raise LLMError("Groq's free limit is used up for now", wait=wait or 60)
            why = {401: "the key was refused", 403: "the key was refused", 404: "that model name was not found"
                   }.get(e.code, f"Groq answered with error {e.code}")
            raise LLMError(why)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise LLMError("Groq could not be reached")
        except (KeyError, IndexError, ValueError):
            raise LLMError("Groq's reply could not be read")


def _clean(item, n_options):
    """A validated verdict, or None if the reply does not fit the options we sent."""
    if not isinstance(item, dict) or "choice" not in item:
        return None                     # a reply with no choice at all is unreadable; only an explicit null is a pass
    choice = item.get("choice")
    if choice is not None:
        if isinstance(choice, bool) or not isinstance(choice, (int, float)) or int(choice) != choice:
            return None
        choice = int(choice)
        if not 1 <= choice <= n_options:
            return None
        choice -= 1                     # options are numbered from 1 for the model, from 0 here
    reason = " ".join(str(item.get("reason") or "").split())[:MAX_REASON]
    conf = str(item.get("confidence") or "").lower()
    return {"choice": choice, "reason": reason, "confidence": conf if conf in ("high", "medium", "low") else "medium"}


def _agent_stamp():
    """Changes when an agent file changes, so edited instructions are not answered from the cache."""
    try:
        return hashlib.sha256(system_prompt().encode()).hexdigest()[:12]
    except Exception:
        return ""


SWAP_DOWN = {"safe": 0.05, "pays": 0.10, "value": 1.0}   # how far below the best option's chance Groq's choice may sit


def _chance(opt):
    return opt.get("our_estimate", opt.get("bookmaker_chance"))


def _trust_rules(v, game, mode="safe"):
    """Rules in code that hold whatever the prompt files say. Returns the verdict, changed or dropped (None)."""
    opts = game.get("options") or []
    if v["choice"] is not None and len(opts) > 1:
        chances = [_chance(o) for o in opts]
        if all(isinstance(c, (int, float)) for c in chances) and chances[v["choice"]] < max(chances) - SWAP_DOWN.get(mode, 0.05):
            v = {**v, "choice": 0, "confidence": "low",
                 "reason": "Kept the program's first pick, because the other option had a clearly lower chance."}
    if mode == "value" and v["choice"]:                 # a swap may not give away the price: more than 3 points worse is refused
        gap = [(_chance(o) or 0) - (o.get("break_even") or 1) for o in opts]
        if gap[v["choice"]] < gap[0] - 0.03:
            v = {**v, "choice": 0, "confidence": "low", "reason": "Kept the program's first pick, because the other option had a worse price."}
    if v["choice"] is None and (not v["reason"] or v["confidence"] == "low"):
        return None                     # a pass must name a warning and be sure of it; otherwise the rules choose
    has_evidence = bool((game.get("stats") or {}).get("found")) or bool(game.get("web_notes"))
    if not has_evidence and v["confidence"] == "high":
        v = {**v, "confidence": "medium"}   # nothing independent was sent, so nothing can justify high confidence
    return v


def _log(con, game, mode, model, v, first, task="pick"):
    con.execute("CREATE TABLE IF NOT EXISTS llm_log(ts INTEGER, event_id TEXT, mode TEXT, model TEXT, "
                "choice TEXT, engine_first TEXT, confidence TEXT, reason TEXT, basis TEXT, had_stats INTEGER, had_web INTEGER, "
                "choice_label TEXT, first_label TEXT, task TEXT)")
    opts = game.get("options") or []
    pick = opts[v["choice"]]["say"] if v["choice"] is not None else "PASS"
    chosen = opts[v["choice"]].get("label") if v["choice"] is not None else None
    con.execute("INSERT INTO llm_log VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(time.time()), str(game["id"]).split("#")[0], mode, model, pick, opts[0]["say"] if opts else "",
                 v["confidence"], v["reason"], game.get("basis"), int(bool((game.get("stats") or {}).get("found"))),
                 int(bool(game.get("web_notes"))), chosen, opts[0].get("label") if opts else None, task))


def _key(game, mode, model, task="pick"):
    raw = json.dumps({"g": {k: v for k, v in game.items() if k != "id"}, "m": mode, "model": model, "agent": _agent_stamp(),
                      "t": task}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _never_raise(empty):
    """Whatever goes wrong inside Groq's layer, the page still opens and the built-in rules choose."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            try:
                return fn(*a, **k)
            except Exception:
                logging.getLogger("codematch").exception("Groq layer failed in %s", fn.__name__)
                return empty(), "Groq could not be used just now, so the built-in rules chose."
        return wrapper
    return deco


@_never_raise(dict)
def judge(con, games, mode, task="pick", final=False):
    """({game id: {choice (0-based option or None), reason, confidence}}, note).
    games: [{id, match, tournament, kickoff, basis, options: [{say, odds, chance, ...}]}].
    final: a readable but unsure answer counts as leaving the program's pick in place, instead of as no answer.
    note is None when all is well, otherwise one line saying why the built-in rules were used."""
    cfg = config(con)
    if not (cfg["key"] and cfg["on"]) or not games:
        return {}, None
    _ensure(con)
    now = int(time.time())
    out, todo = {}, []
    for g in games:
        row = con.execute("SELECT body, saved_at FROM llm_cache WHERE key = ?", (_key(g, mode, cfg["model"], task),)).fetchone()
        if row and now - (row["saved_at"] or 0) < CACHE_SECONDS:
            out[g["id"]] = json.loads(row["body"])
        else:
            todo.append(g)
    note = None
    if todo and _paused_note(con):
        return out, _paused_note(con)
    aid = activity.start(con, "groq", f"Groq reviewing {len(todo)} game{'s' if len(todo) != 1 else ''}", mode) if todo else None
    got_before = len(out)
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        numbered = [{**g, "options": [{"option": n + 1, **o} for n, o in enumerate(g["options"])]} for g in chunk]
        msg = [{"role": "system", "content": system_prompt(task)},
               {"role": "user", "content": json.dumps({"mode": mode, "games": numbered}, ensure_ascii=False)}]
        try:
            reply = json.loads(_call(cfg, msg))
        except LLMError as e:
            if e.wait:
                _pause(con, e.wait)
                note = _paused_note(con) or f"{e}, so the built-in rules chose."
            else:
                note = f"{e}, so the built-in rules chose."
            break
        except ValueError:
            note = "Groq's reply could not be read, so the built-in rules chose."
            break
        listed = reply.get("games") if isinstance(reply, dict) else reply      # a bare list of verdicts is fine too
        by_id = {str(x.get("id")): x for x in (listed if isinstance(listed, list) else []) if isinstance(x, dict)}
        if not by_id:
            note = "Groq's reply had no usable answers, so the built-in rules chose."
            break
        chunk_verdicts = {}
        for g in chunk:
            v = _clean(by_id.get(str(g["id"])), len(g["options"]))
            raw, v = v, _trust_rules(v, g, mode) if v else None
            if v is None and raw is not None and final:
                v = {"choice": 0, "confidence": "low", "reason": "The supervisor was unsure but named no warning, so the program's pick stands."}
            if v is not None:
                chunk_verdicts[g["id"]] = (g, v)
        passes = [i for i, (g, v) in chunk_verdicts.items() if v["choice"] is None]
        if len(chunk) >= 4 and len(passes) * 2 > len(chunk):
            for i in passes:                       # leaving out most of a batch is not trusted; the rules choose instead
                del chunk_verdicts[i]
            note = "Groq left out most of the games in one batch, which is not trusted, so the built-in rules chose for those."
        for i, (g, v) in chunk_verdicts.items():
            out[i] = v                              # the verdict is used even if saving it fails below
            try:
                _log(con, g, mode, cfg["model"], v, None, task)
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)",
                            (_key(g, mode, cfg["model"], task), now, json.dumps(v)))
            except sqlite3.OperationalError:
                note = note or "Groq's answers could not be saved just now (the database was busy), so they will be asked for again."
        try:
            con.commit()
        except sqlite3.OperationalError:
            pass
    if aid is not None:
        decided = len(out) - got_before
        activity.finish(con, aid, "error" if (note and not decided) else "done",
                        f"{decided} decided" + (f". {note}" if note else ""))
    try:                                         # the other reviewers vote; any trouble leaves Groq's verdicts as they are
        from . import council
        out, cnote = council.apply(con, games, mode, out, task)
        note = note or cnote
    except Exception:
        logging.getLogger("codematch").exception("Council failed")
    return out, note


MODELS_URL = "https://api.groq.com/openai/v1/models"
_NOT_CHAT = ("whisper", "tts", "guard", "orpheus", "embed", "playai", "safeguard")


def list_models(con):
    """(models, message): the chat models this key can use right now, asked from Groq. Names change over time, so the
    Settings page asks instead of trusting a name saved in the app."""
    cfg = config(con)
    if not cfg["key"]:
        return [], "No key saved yet."
    req = urllib.request.Request(MODELS_URL, headers={"Authorization": f"Bearer {cfg['key']}", "User-Agent": "CodeMatch/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        rows = data["data"]
    except urllib.error.HTTPError as e:
        return [], {401: "the key was refused", 403: "the key was refused"}.get(e.code, f"Groq answered with error {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError):
        return [], "Groq could not be reached"
    except (KeyError, ValueError, TypeError):
        return [], "Groq's reply could not be read"
    out = []
    for m in rows if isinstance(rows, list) else []:
        mid = str((m or {}).get("id") or "")
        if mid and m.get("active", True) and not any(w in mid.lower() for w in _NOT_CHAT):
            out.append({"id": mid, "context": m.get("context_window"), "owner": m.get("owned_by")})
    return sorted(out, key=lambda m: m["id"]), None


def test_connection(con):
    """(ok, message) from one tiny request, for the Settings page."""
    cfg = config(con)
    if not cfg["key"]:
        return False, "No key saved yet."
    try:
        text = _call(cfg, [{"role": "system", "content": 'Reply with JSON only: {"ok": true}'},
                           {"role": "user", "content": "ping"}], timeout=15)
        return (True, f"Groq answered with {cfg['model']}.") if "ok" in text else (False, "Groq's reply could not be read.")
    except LLMError as e:
        hint = " Press Find working models below and pick one." if "model name" in str(e) else ""
        return False, f"Not working: {e}.{hint}"


def _json_from(text):
    """The first JSON object in a reply, even if the model wrapped it in words or a code fence."""
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text or "", re.S)
        if not m:
            raise ValueError("no json")
        return json.loads(m.group(0))


def _clean_notes(reply):
    """Notes that name a source and use a known type, trimmed. Anything else is dropped."""
    out = []
    for n in (reply.get("notes") or [])[:5] if isinstance(reply, dict) else []:
        if not isinstance(n, dict):
            continue
        text = " ".join(str(n.get("text") or "").split())[:200]
        src = " ".join(str(n.get("source") or "").split())[:80]
        kind = str(n.get("type") or "other").lower()
        if text and src:
            out.append({"type": kind if kind in NOTE_TYPES else "other", "text": text, "source": src})
    return out


@_never_raise(dict)
def research(con, games, cached_only=False):
    """Look up the games that have no stats, on the web, with Groq's search model.
    games: [{id, match, tournament, kickoff, ...}]. Returns ({id: [notes]}, note). Notes are unverified and
    are only ever used to lower trust, never to raise it. Failures give no notes and one line for the page."""
    cfg = config(con)
    if not (cfg["key"] and cfg["on"] and cfg["research"]) or not games:
        return {}, None
    _ensure(con)
    now = int(time.time())
    out, todo = {}, []
    for g in games:
        k = "web:" + hashlib.sha256(json.dumps([g["match"], g.get("kickoff"), cfg["research_model"]]).encode()).hexdigest()
        row = con.execute("SELECT body, saved_at FROM llm_cache WHERE key = ?", (k,)).fetchone()
        if row and now - (row["saved_at"] or 0) < RESEARCH_SECONDS:
            out[g["id"]] = json.loads(row["body"])
        else:
            todo.append((g, k))
    note = None
    if cached_only:
        return out, None
    if todo and _paused_note(con, "groq_pause_research"):
        return out, _paused_note(con, "groq_pause_research")
    if len(todo) > RESEARCH_MAX:
        note = f"Web research covered {RESEARCH_MAX} games this time; reload to cover the rest."
        todo = todo[:RESEARCH_MAX]

    aid = activity.start(con, "web", f"Looking up {len(todo)} game{'s' if len(todo) != 1 else ''} online") if todo else None

    def one(item):
        g, _k = item
        ask = {"match": g["match"], "competition": g.get("tournament"), "kickoff": g.get("kickoff")}
        msg = [{"role": "system", "content": _read("RESEARCH.md") + '\nReply with JSON only: {"notes": [{"type": "injury|suspension|lineup|rotation|form|motivation|weather|other", "text": "...", "source": "..."}]}'},
               {"role": "user", "content": json.dumps(ask, ensure_ascii=False)}]
        try:
            return item, _clean_notes(_json_from(_call(cfg, msg, timeout=RESEARCH_TIMEOUT, json_mode=False, model=cfg["research_model"]))), None
        except LLMError as e:
            if e.wait:
                waits.append(e.wait)            # saved below, in the main thread, because the database stays there
            return item, None, str(e)
        except ValueError:
            return item, [], None           # an unreadable reply counts as nothing found, and is not kept

    started = time.time()
    waits = []
    with ThreadPoolExecutor(max_workers=3) as pool:          # the web calls run in threads, the database stays here
        futures = [pool.submit(one, it) for it in todo]
        for f in futures:
            left = max(1, RESEARCH_BUDGET_S - (time.time() - started))
            try:
                (g, k), notes, err = f.result(timeout=left)
            except Exception:
                note = note or "Web research took too long for some games, so they went without it."
                continue
            if err:
                note = f"Web research stopped: {err}."
                if waits:
                    _pause(con, max(waits), "groq_pause_research")
                continue
            out[g["id"]] = notes
            if notes is not None:
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)", (k, now, json.dumps(notes)))
                con.commit()                     # a write is never left open while the next web answer is awaited
    con.commit()
    if aid is not None:
        found = sum(1 for g, _k in todo if out.get(g["id"]))
        activity.finish(con, aid, "error" if (note and "stopped" in note) else "done",
                        f"Notes found for {found} of {len(todo)}" + (f". {note}" if note else ""))
    return out, note
