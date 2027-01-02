"""The AI that decides last.

The program has priced every bet. For each game it hands the AI one sheet: the best priced bets with what each one means, what the odds
say about the game, and the stats of both teams. The AI says which one bet to take, or to leave the game out. Its reason is checked against
the sheet: an answer with a number or a piece of news that is not on it is thrown out and asked for again. The AI only chooses between what it is given. It cannot add a pick, change a number or see anything the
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
import urllib.error
import urllib.request

from .. import store
from . import activity, today

URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-120b"
RETIRED = {"llama-3.3-70b-versatile": DEFAULT_MODEL, "llama-3.1-8b-instant": "openai/gpt-oss-20b"}       # Groq names the successors itself
CACHE_SECONDS = 6 * 3600       # the same facts get the same answer, so reloading a page costs nothing
BATCH = 3                      # games per request: a free account has 8,000 tokens a minute and 100 requests a day
MAX_TOKENS = 2200              # the thinking counts too
TIMEOUT = 40
MAX_REASON = 200
DEARER = 2.0                   # the same as ranking.DEARER

AGENT_DIR = pathlib.Path(__file__).resolve().parent.parent / "agent"
_ORDER_START = ("ROLE.md", "BOUNDARIES.md", "DECISION_PROCESS.md", "MARKETS.md")
_ORDER_END = ("OUTPUT.md",)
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
        text += ("\n\nTask: this is a slip review. Each game has one option, the pick already on the slip. Choose 1 to keep it. Choose null only "
                 "when a stat on the sheet speaks clearly against it, and name that stat.")
    if task == "audit":
        text += ("\n\nTask: this is an audit of a booking code. Option 1 is the pick already in the code and option 2, where there is one, is a safer "
                 "swap. Choose 1 to keep, 2 to swap, or null to leave the game out. Swap only when option 2 is clearly more likely to win.")
    return text


class LLMError(Exception):
    def __init__(self, msg="", wait=None):
        super().__init__(msg)
        self.wait = wait                  # seconds Groq asked us to wait, when the free limit was hit


_LOCKS = {}                               # one request at a time per model, so reviews do not compete for the same tokens
_LOCKS_GUARD = threading.Lock()
_USED = threading.local()                 # .tokens: what the last request of this thread cost, from Groq's own count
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
    return f"Groq's free limit is used up until about {time.strftime('%H:%M', time.localtime(t))}."


def config(con):
    s = store.settings(con) or {}
    key = (os.environ.get("GROQ_API_KEY") or s.get("groq_key") or "").strip()
    model = (s.get("groq_model") or DEFAULT_MODEL).strip()
    return {"key": key, "model": RETIRED.get(model, model),
            "on": bool(s.get("groq_on", True)), "from_env": bool(os.environ.get("GROQ_API_KEY")),
            "strict": today.STRONG or bool(s.get("groq_strict", True))}


def active(con):
    c = config(con)
    return bool(c["key"] and c["on"])


def _ensure(con):
    con.execute("CREATE TABLE IF NOT EXISTS llm_cache(key TEXT PRIMARY KEY, saved_at INTEGER, body TEXT)")


def _call(cfg, messages, timeout=TIMEOUT, json_mode=True, model=None):
    """One request to Groq; the reply text. Raises LLMError with a short reason a person can read."""
    payload = {"model": model or cfg["model"], "messages": messages, "temperature": 0, "max_tokens": MAX_TOKENS}
    if "gpt-oss" in payload["model"]:
        payload["reasoning_effort"] = "low"       # these models think before they answer; more than this does not fit the free limit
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
            _USED.tokens = int((data.get("usage") or {}).get("total_tokens") or 0)
            return data["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            if e.code == 400:                                    # the answer was not clean JSON: Groq charges for it and sends it along, so it is read here
                got = _failed_answer(e)
                if got:
                    return got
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


def _failed_answer(e):
    """The answer inside Groq's "could not make valid JSON" error, as clean JSON, or None."""
    try:
        text = json.loads(e.read().decode("utf-8"))["error"]["failed_generation"]
        return json.dumps(_json_from(text))
    except Exception:
        return None


# ---------- what the free limits were spent on ----------
def _day():
    return time.strftime("%Y-%m-%d", time.gmtime())


def tally(con, who, tokens=0, decided=0, requests=1):
    """Count a request with what it cost and how many games it decided, so spending without a result shows."""
    key = f"ai_use:{_day()}"
    got = (store.get_blob(con, key) or [{}])[0]
    row = got.get(who) or {"requests": 0, "tokens": 0, "decided": 0}
    got[who] = {"requests": row["requests"] + requests, "tokens": row["tokens"] + tokens, "decided": row["decided"] + decided}
    try:
        store.put_blob(con, key, "meta", got)
    except sqlite3.OperationalError:
        pass


def used_today(con):
    got = (store.get_blob(con, f"ai_use:{_day()}") or [{}])[0]
    return {w: got.get(w) or {"requests": 0, "tokens": 0, "decided": 0} for w in ("groq", "standin")}


MIXED = True                   # the options are sent in an order that says nothing, so the AI cannot lean on the system's own first pick


def _order(game):
    """The order in which the options of a game are sent: [index in the sheet]. It hangs on the game and the bets alone, so the same question reads the same."""
    n = len(game.get("options") or [])
    if not MIXED or n < 2:
        return list(range(n))
    name = lambda i: f"{game.get('id')}|{game['options'][i].get('label') or game['options'][i].get('bet') or i}"
    return sorted(range(n), key=lambda i: hashlib.md5(name(i).encode()).hexdigest())


def read_answer(item, game, task="pick"):
    """_clean() for an answer to messages(): its option numbers put back in the order of the sheet."""
    v = _clean(item, len(game["options"]))
    if v and task == "pick":
        at = _order(game)
        v.update({k: at[v[k]] for k in ("choice", "second") if v.get(k) is not None})
    return v


def _renumber(text, new):
    return re.sub(r"(ptions? )(\d+)( and )?(\d+)?", lambda m: m[1] + str(new[int(m[2])]) + (m[3] or "") + (str(new[int(m[4])]) if m[4] else ""), text)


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
    out = {"choice": choice, "reason": reason, "confidence": conf if conf in ("high", "medium", "low") else "medium"}
    second = item.get("second")
    if choice is not None and isinstance(second, int) and not isinstance(second, bool) and 1 <= second <= n_options and second - 1 != choice:
        out["second"] = second - 1
    return out


def _agent_stamp():
    """Changes when an agent file changes, so edited instructions are not answered from the cache."""
    try:
        return hashlib.sha256(system_prompt().encode()).hexdigest()[:12]
    except Exception:
        return ""


SWAP_DOWN = {"cost": 1.0, "safe": 0.05, "pays": 0.10, "value": 1.0}   # how far below the best option's chance Groq's choice may sit


def _chance(opt):
    if opt.get("chance_pct") is not None:
        return opt["chance_pct"] / 100
    return opt.get("our_estimate", opt.get("bookmaker_chance"))


# ---------- the checker ----------
_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_NEWS = re.compile(r"\b(injur\w*|suspen\w*|banned|news|rumou?r\w*|transfer\w*|manager|coach|weather|rain|motivat\w*|derby|must.win|revenge|fatigue\w*|line.?up\w*|sidelined)\b", re.I)
_PROMISE = re.compile(r"\b(guarantee\w*|certain(?:ly)? to|can(?:'|no)t lose|sure (?:bet|win|thing)|banker|lock|will definitely)\b", re.I)


def _numbers(x, out):
    """Every number on the sheet, with the forms it may be quoted in: rounded, and a share as a percentage."""
    if isinstance(x, dict):
        for v in x.values():
            _numbers(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _numbers(v, out)
    elif isinstance(x, bool) or x is None:
        pass
    elif isinstance(x, (int, float)):
        out.update({abs(float(x)), abs(float(round(x))), abs(round(float(x), 1)), abs(round(float(x), 2))})
        if 0 < abs(x) < 1:
            out.update({float(round(abs(x) * 100)), round(abs(x) * 100, 1)})
    else:
        text = str(x)
        for n in _NUM.findall(text):
            _numbers(float(n.replace(",", ".")), out)
        if re.fullmatch(r"[WDL]{1,10}", text):                  # "WWLDW": the wins, draws and losses may be counted
            out.update({float(text.count(c)) for c in "WDL"} | {float(len(text))})
    return out


def unfounded(reason, game):
    """What in this reason does not stand on the sheet, or None. A number, a piece of news, or a promise."""
    m = _PROMISE.search(reason or "")
    if m:
        return f'promises something ("{m.group(0)}")'
    sheet = {k: v for k, v in game.items() if k not in ("id", "kickoff", "slot")}
    m = _NEWS.search(reason or "")
    if m and m.group(0).lower() not in json.dumps(sheet, ensure_ascii=False).lower():
        return f'speaks of "{m.group(0)}", which is not on the sheet'
    names = f"{game.get('match') or ''} {game.get('tournament') or ''}"
    known = _numbers(sheet, set()) | {1.0, 2.0, 90.0, 100.0}
    for n in _NUM.findall(re.sub(r"\s+", " ", reason or "")):
        if float(n.replace(",", ".")) not in known and n not in names:
            return f"uses the number {n}, which is not on the sheet"
    return None


def _trust_rules(v, game, mode="safe"):
    """Rules in code that hold whatever the prompt files say. Returns the verdict, changed or dropped (None)."""
    opts = game.get("options") or []
    if v["choice"] is not None and len(opts) > 1:
        chances = [_chance(o) for o in opts]
        if all(isinstance(c, (int, float)) for c in chances) and chances[v["choice"]] < max(chances) - SWAP_DOWN.get(mode, 0.05):
            v = {**v, "choice": 0, "confidence": "low",
                 "reason": "Kept the program's first pick, because the other option had a clearly lower chance."}
    if mode == "value" and v["choice"]:                 # a swap may not give away the price: more than 3 points worse is refused
        gap = [(_chance(o) or 0) - (o.get("break_even") or 1 / (o.get("odds") or 1)) for o in opts]
        if gap[v["choice"]] < gap[0] - 0.03:
            v = {**v, "choice": 0, "confidence": "low", "reason": "Kept the program's first pick, because the other option had a worse price."}
    if v["choice"] is None and (not v["reason"] or v["confidence"] == "low"):
        return None                     # a pass must name a warning and be sure of it; otherwise the rules choose
    if v["choice"] is None and mode in ("cost", "pays") and game.get("odds_say") and not (game.get("stats") or {}).get("found"):
        return None                     # no stats on the sheet, so no stat can speak against the game
    if v["reason"]:
        why = unfounded(v["reason"], game)
        if why:
            logging.getLogger("codematch").info("The AI's answer on %s was thrown out: it %s.", game.get("match"), why)
            return None
    costs = [o.get("cost") for o in opts]
    if mode == "cost" and v["choice"] and all(isinstance(c, (int, float)) for c in costs) and costs[v["choice"]] > costs[0] + DEARER:
        if not _numbers([game.get("stats") or {}, game.get("odds_say") or {}], set()) & {float(n.replace(",", ".")) for n in _NUM.findall(v["reason"])}:
            return None                     # it costs the person more than the cheapest bet, so it needs a fact from the sheet
    has_evidence = bool((game.get("stats") or {}).get("found"))
    if not has_evidence and v["confidence"] == "high":
        v = {**v, "confidence": "medium"}   # nothing independent was sent, so nothing can justify high confidence
    return v


def settle(v, game, mode, task="pick"):
    """The decision that stands, from one readable answer. An answer the checker refuses is not bought again: the same question gets the same
    answer, and the free limit pays twice. A choice whose reason quotes a number that is not on the sheet stands without that reason. Built on
    news, a promise or too dear, it falls back to the system's own first pick. In a check of a slip or a code (task) a refused answer decides nothing."""
    got = _trust_rules(v, game, mode)
    if got is None and task != "pick" and today.STRONG:            # the last layer before a code: what the AI does not want is not offered, even when its reason is weak
        why = unfounded(v["reason"], game)
        return {**v, "reason": "" if why else v["reason"]}
    if got is not None or task != "pick":
        return got
    why = unfounded(v["reason"], game) if v["reason"] else None
    if v["choice"] is not None and why and why.startswith("uses the number"):
        kept = _trust_rules({**v, "reason": ""}, game, mode)
        if kept is not None:
            return {**kept, "confidence": "low", "reason": "The AI chose this bet. Its reason quoted a number that is not in the facts, so it is not shown."}
    return {"choice": 0, "confidence": "low", "stood_in": True, "reason": "The AI gave no answer that stands on the facts, so the system's own pick stays."}


LOG_COLS = {"ts": "INTEGER", "event_id": "TEXT", "mode": "TEXT", "model": "TEXT", "choice": "TEXT", "engine_first": "TEXT", "confidence": "TEXT", "reason": "TEXT",
            "basis": "TEXT", "had_stats": "INTEGER", "had_web": "INTEGER", "choice_label": "TEXT", "first_label": "TEXT", "task": "TEXT",
            "choice_odds": "REAL", "first_odds": "REAL", "choice_prob": "REAL", "first_prob": "REAL"}


def _log(con, game, mode, model, v, first=None, task="pick"):
    """Write down what the AI chose beside what the program would have chosen, each with its odds and chance."""
    con.execute(f"CREATE TABLE IF NOT EXISTS llm_log({', '.join(f'{k} {t}' for k, t in LOG_COLS.items())})")
    have = {r["name"] for r in con.execute("PRAGMA table_info(llm_log)")}
    for k, t in LOG_COLS.items():
        if k not in have:
            con.execute(f"ALTER TABLE llm_log ADD COLUMN {k} {t}")
    opts = game.get("options") or []
    top, got = opts[0] if opts else {}, opts[v["choice"]] if v["choice"] is not None else {}
    say = lambda o: o.get("bet") or o.get("say") or ""
    row = {"ts": int(time.time()), "event_id": str(game["id"]).split("#")[0], "mode": mode, "model": model, "choice": say(got) if got else "PASS", "engine_first": say(top),
           "confidence": v["confidence"], "reason": v["reason"], "basis": game.get("basis"), "had_stats": int(bool((game.get("stats") or {}).get("found"))), "had_web": 0,
           "choice_label": got.get("label"), "first_label": top.get("label"), "task": "unused" if v.get("stood_in") else task, "choice_odds": got.get("odds"), "first_odds": top.get("odds"),
           "choice_prob": _chance(got) if got else None, "first_prob": _chance(top) if top else None}
    con.execute(f"INSERT INTO llm_log({', '.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))


def messages(games, mode, task):
    """What is sent: the instructions, then the sheets. The bet's internal name stays here."""
    numbered = []
    for g in games:
        order = _order(g) if task == "pick" else list(range(len(g["options"])))
        new = {i + 1: n + 1 for n, i in enumerate(order)}
        sheet = {**{k: v for k, v in g.items() if k not in ("kickoff", "slot")},
                 "options": [{"option": n + 1, **{k: v for k, v in g["options"][i].items() if k != "label"}} for n, i in enumerate(order)]}
        if sheet.get("together"):
            sheet["together"] = [_renumber(t, new) for t in sheet["together"]]
        numbered.append(sheet)
    return [{"role": "system", "content": system_prompt(task)},
            {"role": "user", "content": json.dumps({"mode": mode, "games": numbered}, ensure_ascii=False, separators=(",", ":"))}]


def _key(game, mode, model, task="pick"):
    raw = json.dumps({"g": {k: v for k, v in game.items() if k not in ("id", "slot")}, "m": mode, "model": model, "agent": _agent_stamp(),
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
                return empty(), "Groq could not be used just now."
        return wrapper
    return deco


@_never_raise(dict)
def judge(con, games, mode, task="pick"):
    """({game id: {choice (0-based option or None), reason, confidence}}, note).
    games: [{id, match, tournament, kickoff, basis, options: [{say, odds, chance, ...}]}].
    Every readable answer is settled at once (settle) and kept, also a refused one, so no game is paid for twice.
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
            kept = json.loads(row["body"])
            if not kept.get("refused"):
                out[g["id"]] = kept
        else:
            todo.append(g)
    note = None
    if todo and _paused_note(con):
        return out, _paused_note(con)
    aid = activity.start(con, "groq", f"Groq reviewing {len(todo)} game{'s' if len(todo) != 1 else ''}", activity.WHAT.get(task, ""), activity.looking(todo)) if todo else None
    got_before = len(out)
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        msg, _USED.tokens = messages(chunk, mode, task), 0
        try:
            reply = json.loads(_call(cfg, msg))
        except LLMError as e:
            if e.wait:
                _pause(con, e.wait)
                note = _paused_note(con) or f"{e}."
            else:
                note = f"{e}."
            break
        except ValueError:
            tally(con, "groq", _USED.tokens)
            note = "Groq's reply could not be read."
            break
        listed = reply.get("games") if isinstance(reply, dict) else reply      # a bare list of verdicts is fine too
        by_id = {str(x.get("id")): x for x in (listed if isinstance(listed, list) else []) if isinstance(x, dict)}
        if not by_id:
            tally(con, "groq", _USED.tokens)
            note = "Groq's reply had no usable answers."
            break
        chunk_verdicts, refused = {}, []
        for g in chunk:
            raw = read_answer(by_id.get(str(g["id"])), g, task)
            v = settle(raw, g, mode, task) if raw else None
            if v is not None:
                chunk_verdicts[g["id"]] = (g, v)
            elif raw is not None:
                refused.append(g)
        passes = [i for i, (g, v) in chunk_verdicts.items() if v["choice"] is None]
        if task != "pick" and not today.STRONG and len(chunk) >= 3 and len(passes) * 2 > len(chunk):
            for i in passes:                       # flagging most of a slip at once is not trusted; for picks each pass already had to stand on a stat
                refused.append(chunk_verdicts.pop(i)[0])
            note = "Groq left out most of the games in one batch, which is not trusted."
        for i, (g, v) in chunk_verdicts.items():
            out[i] = v                              # the verdict is used even if saving it fails below
            try:
                _log(con, g, mode, cfg["model"], v, None, task)
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)",
                            (_key(g, mode, cfg["model"], task), now, json.dumps(v)))
            except sqlite3.OperationalError:
                note = note or "Groq's answers could not be saved just now (the database was busy), so they will be asked for again."
        try:
            for g in refused:                       # known not to help: not asked again while the facts are the same
                con.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?,?)", (_key(g, mode, cfg["model"], task), now, '{"refused": true}'))
            con.commit()
        except sqlite3.OperationalError:
            pass
        tally(con, "groq", _USED.tokens, len(chunk_verdicts))
    if aid is not None:
        decided = len(out) - got_before
        activity.finish(con, aid, "error" if (note and not decided) else "done",
                        f"{decided} decided" + (f". {note}" if note else ""), activity.decided(todo, out))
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
