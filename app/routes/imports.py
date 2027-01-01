"""Import: upload or paste what the console code downloaded (or anything copied from the Network tab).
Also clearing old data before a fresh import."""
import os
import sqlite3
import tempfile
import time

from flask import Blueprint, current_app, render_template, request, send_file

from .. import store
from ..db import get_db
from ..analysis import council, features, llm, outside, today
from ..sources.sportybet import importer, snippets

bp = Blueprint("imports", __name__, url_prefix="/import")


def _page(msgs=(), models=None, or_list=None):
    from .bridge import is_key_pinned, key
    con = get_db()
    cfg = llm.config(con)
    from ..analysis import record
    from . import now_ms
    health = record.data_health(con, now_ms())
    groq = {"saved": bool(cfg["key"]), "tail": cfg["key"][-4:], "model": cfg["model"], "on": cfg["on"], "strict": cfg["strict"], "always": today.STRONG, "from_env": cfg["from_env"]}
    cc = council.config(con)
    cncl = {"saved": bool(cc["key"]), "tail": cc["key"][-4:], "models": cc["models"], "on": cc["on"], "from_env": cc["from_env"],
            "left": council.left_today(con), "cap": council.DAILY_CAP}
    return render_template("imports/index.html", msgs=msgs, groq=groq, council=cncl, odds=_odds_state(con), ai_use=llm.used_today(con), or_list=or_list, health=health, directory_snippet=snippets.directory_snippet(),
                           bb_directory_snippet=snippets.basketball_directory_snippet(),
                           counts=store.counts(con), old_n=store.old_counts(con), undo=_undo_time(), models=models, bookmarklet=snippets.bookmarklet(request.host_url, key(con)),
                           bridge_pinned=is_key_pinned(), samples=store.unread_samples(con), need_stats=bool(store.settings(con).get("stats_first")),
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


def _odds_state(con):
    c = outside.config(con)
    return {"saved": bool(c["key"]), "tail": c["key"][-4:], "left": c["left"], "from_env": c["from_env"], "cap": outside.DAY_CAP, "cost": outside.COST}


@bp.post("/outside")
def outside_save():
    """The Odds API key: saved in this app's own settings, tested with a request that costs no credits, never shown again."""
    con, key_ = get_db(), (request.form.get("odds_key") or "").strip()
    if request.form.get("forget"):
        store.save_settings(con, odds_key="", odds_left=None)
        return _page([(True, "The Odds API key was removed.")])
    if key_:
        store.save_settings(con, odds_key=key_, odds_left=None)
    return _page([outside.test_connection(con)])


def _groq_store():
    con = get_db()
    key = (request.form.get("key") or "").strip()
    values = {"groq_model": (request.form.get("model") or llm.DEFAULT_MODEL).strip() or llm.DEFAULT_MODEL,
              "groq_on": bool(request.form.get("on")),
              "groq_strict": bool(request.form.get("strict"))}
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
    """Use one of the models Groq listed, for the review, then test it."""
    con = get_db()
    name = " ".join((request.form.get("model") or "").split())
    if not name or len(name) > 120:
        return _page([(False, "Pick a model from the list.")])
    store.save_settings(con, groq_model=name)
    ok, msg = llm.test_connection(con)
    return _page([(True, f"Saved {name} for reviewing picks."), (ok, msg)])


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
    store.save_settings(con, stats_first=on)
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
    return _page([(True, "Stand in settings saved.")])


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
    return _page([(True, f"{name} added as a stand in. It keeps the last {council.MAX_REVIEWERS} you pick.")])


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
    elif what == "old":
        g, c = store.tidy(con, vacuum=True)
        msgs = [(True, f"Cleared {g} finished games and {c} finished codes. Your upcoming games, live codes and results stay.")]
    elif what == "codes":
        msgs = [(True, f"Deleted all {store.delete_all_codes(con)} codes. Your games and results stay.")]
    elif what == "everything":
        bets_too = bool(request.form.get("bets_too"))
        try:
            saved = _backup_before_start_over(con)
        except (OSError, sqlite3.Error) as e:
            return _page([(False, f"Nothing was deleted, because the backup could not be made first ({e}).")])
        n_codes, n_games = store.start_over(con, bets_too)
        msgs = [(True, f"Started over. Deleted {n_codes} codes and {n_games} games, with all their stats, AI answers and "
                       "track record. Your keys and settings are kept, and your CodeMatch bookmark still works."
                       + ("" if bets_too else " Your recorded bets are kept.")
                       + (" A backup was made first: Undo is below." if saved else "")),
                (True, "Next: open Value Singles and press \"Fetch only leagues with games in the next 2 days\".")]
    else:
        msgs = [(False, "Nothing deleted.")]
    return _page(msgs)


def _undo_time():
    """When the last start over was, for the Undo button; None when there is nothing to undo."""
    _, saved = _backups()
    return int(os.path.getmtime(saved[0]) * 1000) if saved else None


KEEP_BACKUPS = 3


def _backups():
    """The backups made before each start over, newest first."""
    folder = os.path.join(os.path.dirname(current_app.config["DB_PATH"]) or ".", "backups")
    try:
        names = sorted((n for n in os.listdir(folder) if n.startswith("before-start-over-") and n.endswith(".db")), reverse=True)
    except OSError:
        names = []
    return folder, [os.path.join(folder, n) for n in names]


def _backup_before_start_over(con):
    """Copy the database next to itself before it is emptied, keeping the last few. An app with nothing in it makes no
    copy, so pressing Start over twice can't push out the one worth having."""
    if not any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
               for t in ("events", "codes", "bets", "shown_picks", "team_form_cache", "historical_matches")):
        return None
    folder, old = _backups()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("before-start-over-%Y%m%d-%H%M%S.db"))
    dst = sqlite3.connect(path + ".part")
    try:
        con.backup(dst)
    finally:
        dst.close()
    os.replace(path + ".part", path)
    for p in [p for p in old if p != path][KEEP_BACKUPS - 1:]:
        try:
            os.remove(p)
        except OSError:
            pass
    return path


@bp.post("/undo-start-over")
def undo_start_over():
    """Put back the database as it was before the last start over. Today's keys and settings stay, and no old fetch
    comes back with it."""
    from .bridge import clear_leftovers
    _, saved = _backups()
    if not saved:
        return _page([(False, "There is no start over to undo.")])
    con = get_db()
    now_settings = store.settings(con)
    src = sqlite3.connect(saved[0])
    try:
        src.backup(con)
    except sqlite3.Error as e:
        return _page([(False, f"Could not undo: {e}. Nothing was changed.")])
    finally:
        src.close()
    store.save_settings(con, **now_settings)
    clear_leftovers(con)
    c = store.counts(con)
    return _page([(True, f"Undone. {c['codes']} codes and {c['games']} games are back.")])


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
