"""Import: upload or paste what the console code downloaded (or anything copied from the Network tab).
Also clearing old data before a fresh import."""
import os
import sqlite3
import tempfile
import time

from flask import Blueprint, render_template, request, send_file

from .. import store
from ..db import get_db
from ..sources.sportybet import importer, snippets

bp = Blueprint("imports", __name__, url_prefix="/import")


def _page(msgs=()):
    from .bridge import is_key_pinned, key
    con = get_db()
    return render_template("imports/index.html", msgs=msgs, directory_snippet=snippets.directory_snippet(),
                           bb_directory_snippet=snippets.basketball_directory_snippet(),
                           counts=store.counts(con), bookmarklet=snippets.bookmarklet(request.host_url, key(con)),
                           bridge_pinned=is_key_pinned())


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
