import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env_file(path=None):
    """Read KEY=value lines from the .env file in the project folder into the environment. A value already set in
    the environment wins, and an empty value is skipped, so a blank template changes nothing."""
    path = path or os.path.join(ROOT, ".env")
    try:
        with open(path, encoding="utf-8-sig") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name, value = name.strip(), value.strip().strip("\"'")
        if name and value and name not in os.environ:
            os.environ[name] = value


load_env_file()


class Config:
    APP_VERSION = "5.0"
    DB_PATH = os.environ.get("CODEMATCH_DB", os.path.join(ROOT, "data", "codematch.db"))
    MAX_CONTENT_LENGTH = 400 * 1024 * 1024     # a whole league's games, or a HAR export, can be 100+ MB
    MAX_FORM_MEMORY_SIZE = 60 * 1024 * 1024    # big pastes into the import box
    SECRET_KEY = os.environ.get("CODEMATCH_SECRET", "dev-only-change-me")
    # names the app answers to; set CODEMATCH_HOST or CODEMATCH_ALLOWED_HOSTS to listen elsewhere
    extra_hosts = set()
    if os.environ.get("CODEMATCH_HOST"):
        extra_hosts.add(os.environ["CODEMATCH_HOST"].lower())
    if os.environ.get("CODEMATCH_ALLOWED_HOSTS"):
        extra_hosts.update(h.strip().lower() for h in os.environ["CODEMATCH_ALLOWED_HOSTS"].split(","))
    ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"} | extra_hosts
