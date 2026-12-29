"""state.json (marks, invited plans, held pushes, daily counters) and runs.jsonl. Counts only."""
import json
import os
import tempfile

from . import config


def _path(name):
    return config.STATE_DIR / name


def load():
    try:
        s = json.loads(_path("state.json").read_text())
    except (OSError, ValueError):
        s = {}
    for k, v in (("marks", {}), ("invited", {}), ("held", []), ("daily", {})):
        s.setdefault(k, v)
    return s


def save(state):
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=config.STATE_DIR, prefix=".state.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, _path("state.json"))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def log_run(record):
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    p = _path("runs.jsonl")
    with open(p, "a") as f:
        f.write(json.dumps(record) + "\n")
    os.chmod(p, 0o600)


def invites_today(state, today):
    d = state["daily"]
    return d.get("invites", 0) if d.get("date") == today else 0


def count_invite(state, today):
    state["daily"] = {"date": today, "invites": invites_today(state, today) + 1}
