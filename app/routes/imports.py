"""Import: upload or paste what the console code downloaded (or anything copied from the Network tab).
Also clearing old data before a fresh import."""
import os
import sqlite3
import tempfile
import time

from flask import Blueprint, render_template, request, send_file

from .. import store
from ..db import get_db
from ..analysis import council, features, llm
from ..sources.sportybet import importer, snippets

bp = Blueprint("imports", __name__, url_prefix="/import")


def _page(msgs=(), models=None, or_list=None):
    from .bridge import is_key_pinned, key
    con = get_db()
    cfg = llm.config(con)
    from ..analysis import record
    from . import now_ms
    health = record.data_health(con, now_ms())
    groq = {"saved": bool(cfg["key"]), "tail": cfg["key"][-4:], "model": cfg["model"], "on": cfg["on"], "research": cfg["research"], "strict": cfg["strict"], "research_model": cfg["research_model"], "from_env": cfg["from_env"]}
    cc = council.config(con)
    cncl = {"saved": bool(cc["key"]), "tail": cc["key"][-4:], "models": cc["models"], "on": cc["on"], "from_env": cc["from_env"],
            "left": council.left_today(con), "cap": council.DAILY_CAP}
    return render_template("imports/index.html", msgs=msgs, groq=groq, council=cncl, or_list=or_list, health=health, directory_snippet=snippets.directory_snippet(),
                           bb_directory_snippet=snippets.basketball_directory_snippet(),
                           counts=store.counts(con), models=models, bookmarklet=snippets.bookmarklet(request.host_url, key(con)),
                           bridge_pinned=is_key_pinned(), samples=store.unread_samples(con), need_stats=store.settings(con).get("need_stats", True) is not False,
                           stats_days=features.stats_max_age_h(con) / 24.0)


@bp.route("/", methods=["GET", "POST"])
def index():
    msgs = []
    if request.method == "POST":
        con = get_db()
        texts = [request.form.get("text", "")]
        for f in request.files.getlist("files"):
            if f and f.filename:
                texts.append(f.read().decode("utf-8", errors="replace"))
        for t in texts:
            if t.strip():
                msgs += importer.import_text(con, t)
        if not msgs:
            msgs = [(False, "Nothing to import: choose a file or paste a response.")]
    return _page(msgs)


def _groq_store():
    con = get_db()
    key = (request.form.get("key") or "").strip()
    values = {"groq_model": (request.form.get("model") or llm.DEFAULT_MODEL).strip() or llm.DEFAULT_MODEL,
              "groq_on": bool(request.form.get("on")),
              "groq_research": bool(request.form.get("research")),
              "groq_strict": bool(request.form.get("strict")),
              "groq_research_model": (request.form.get("research_model") or llm.RESEARCH_MODEL).strip() or llm.RESEARCH_MODEL}
    if key:
        values["groq_key"] = key
    store.save_settings(con, **values)
    return con


@bp.post("/groq")
def groq_save():
    _groq_store()
    return _page([(True, "Groq settings saved.")])


@bp.post("/groq-models")
def groq_models():
    con = _groq_store()
    models, why = llm.list_models(con)
    if why:
        return _page([(False, f"Could not get the model list: {why}.")])
    if not models:
        return _page([(False, "Groq returned no chat models for this key.")])
    return _page([(True, f"Groq says this key can use {len(models)} chat models. Pick one below.")], models=models)


@bp.post("/groq-model")
def groq_model():
    """Use one of the models Groq listed, for the review or for the web lookup, then test it."""
    con = get_db()
    name = " ".join((request.form.get("model") or "").split())
    which = "groq_research_model" if request.form.get("for") == "research" else "groq_model"
    if not name or len(name) > 120:
        return _page([(False, "Pick a model from the list.")])
    store.save_settings(con, **{which: name})
    ok, msg = llm.test_connection(con)
    return _page([(True, f"Saved {name} for {'web lookup' if which == 'groq_research_model' else 'reviewing picks'}."), (ok, msg)])


@bp.post("/stats-age")
def stats_age():
    """How many days old a team's saved stats may be before they are ignored."""
    con = get_db()
    try:
        days = max(1, min(int(float(request.form.get("days", ""))), 60))
    except ValueError:
        return _page([(False, "Type a whole number of days, from 1 to 60.")])
    store.save_settings(con, stats_max_days=days)
    return _page([(True, f"Stats older than {days} days are now ignored until they are fetched again.")])


@bp.post("/need-stats")
def need_stats():
    """Choose whether games without stats are picked at all."""
    con = get_db()
    on = request.form.get("need") == "1"
    store.save_settings(con, need_stats=on)
    return _page([(True, "Games without stats are held back until their stats arrive." if on
                   else "Games without stats are now judged on prices alone, with no edge claimed.")])


@bp.post("/alias")
def alias_save():
    """Tell the app that a bookmaker's team name is the same team as a saved stats name."""
    con = get_db()
    alias = " ".join((request.form.get("alias") or "").split())
    canon = " ".join((request.form.get("canonical") or "").split())
    sport = request.form.get("sport_id") if request.form.get("sport_id") in ("sr:sport:1", "sr:sport:2") else "sr:sport:1"
    if not alias or not canon:
        return _page([(False, "Both names are needed.")])
    con.execute("INSERT OR REPLACE INTO team_aliases_sport(alias, sport_id, canonical_name) VALUES(?,?,?)", (alias, sport, canon))
    con.commit()
    return _page([(True, f"{alias} will now be matched to {canon}.")])


def _council_store():
    con = get_db()
    values = {"council_on": bool(request.form.get("council_on"))}
    models = [" ".join(m.split()) for m in (request.form.get("or_models") or "").replace("\n", ",").split(",")]
    values["or_models"] = ",".join([m for m in models if m and len(m) <= 120][:council.MAX_REVIEWERS])
    key = (request.form.get("or_key") or "").strip()
    if key:
        values["or_key"] = key
    store.save_settings(con, **values)
    return con


@bp.post("/council")
def council_save():
    _council_store()
    return _page([(True, "Council settings saved.")])


@bp.post("/council-test")
def council_test():
    con = _council_store()
    ok, msg = council.test_connection(con)
    return _page([(ok, msg)])


@bp.post("/council-models")
def council_models():
    con = _council_store()
    models, why = council.list_models(con)
    if why:
        return _page([(False, f"Could not get the model list: {why}.")])
    return _page([(True, f"OpenRouter lists {len(models)} free models right now. Pick up to two below.")], or_list=models)


@bp.post("/council-pick")
def council_pick():
    con = get_db()
    name = " ".join((request.form.get("model") or "").split())
    if not name or len(name) > 120:
        return _page([(False, "Pick a model from the list.")])
    cur = [m for m in council.config(con)["models"] if m != name]
    store.save_settings(con, or_models=",".join((cur + [name])[-council.MAX_REVIEWERS:]))
    return _page([(True, f"{name} added to the council. It keeps the last {council.MAX_REVIEWERS} you pick.")])


@bp.post("/groq-test")
def groq_test():
    con = _groq_store()
    ok, msg = llm.test_connection(con)
    return _page([(ok, msg)])


@bp.post("/new-key")
def new_key():
    import secrets
    from .bridge import is_key_pinned
    if is_key_pinned():
        return _page([(False, "This Render/hosted deployment uses CODEMATCH_BRIDGE_KEY from environment variables so the "
                              "bookmark keeps working across restarts. Rotate CODEMATCH_BRIDGE_KEY in your host dashboard to change it.")])
    store.save_settings(get_db(), bridge_key=secrets.token_urlsafe(18), bridge_used=False)
    return _page([(True, "New key made. Your old CodeMatch bookmark no longer works: delete it and drag the new one below "
                         "to your bookmarks bar.")])


@bp.post("/clear")
def clear():
    con = get_db()
    what = request.form.get("what")
    if what == "old_games":
        n = store.delete_events(con, before_ms=int(time.time() * 1000) - 86400000)
        msgs = [(True, f"Deleted {n} games that kicked off more than a day ago.")]
    elif what == "games":
        n = store.delete_events(con)
        msgs = [(True, f"Deleted all {n} games and imported leagues. Codes are kept.")]
    elif what == "everything":
        n_codes, n_games = store.delete_everything(con)
        msgs = [(True, f"Deleted {n_codes} codes and {n_games} games. The league directory is kept.")]
    else:
        msgs = [(False, "Nothing deleted.")]
    return _page(msgs)


@bp.get("/backup")
def backup():
    """Download a consistent SQLite snapshot of your database (useful before Render sleeps/redeploys)."""
    con = get_db()
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    dst = sqlite3.connect(tmp_path)
    try:
        con.backup(dst)
    finally:
        dst.close()
    with open(tmp_path, "rb") as fh:
        data = fh.read()
    try:
        os.remove(tmp_path)
    except OSError:
        pass
    import io
    return send_file(io.BytesIO(data), mimetype="application/octet-stream",
                     as_attachment=True, download_name="codematch_backup.db")


@bp.post("/restore")
def restore():
    """Restore a previously downloaded SQLite DB snapshot (validates SQLite header + schema)."""
    f = request.files.get("db_file")
    if not f or not f.filename:
        return _page([(False, "Choose a codematch_backup.db file to restore.")])
    raw = f.read()
    if not raw.startswith(b"SQLite format 3\x00"):
        return _page([(False, "Invalid file: not a valid SQLite 3 database snapshot.")])
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        src = sqlite3.connect(tmp_path)
        try:
            src.execute("SELECT COUNT(*) FROM events").fetchone()
            src.backup(get_db())
        finally:
            src.close()
        return _page([(True, "Database snapshot restored cleanly.")])
    except sqlite3.DatabaseError as exc:
        return _page([(False, f"Could not restore database: {exc}")])
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
