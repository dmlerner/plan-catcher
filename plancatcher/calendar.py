"""Read magic-todo's calendar cache (read-only). rows() returns None when the cache is unusable."""
import json
import time
from datetime import timedelta

from . import config


def rows(now, directory=None):
    """Rows for the next CALENDAR_DAYS days (day, time, end, title, all_day), or None = unknown
    (status.json failing, older than 2 h, or missing)."""
    d = directory or config.CALENDAR_DIR
    try:
        status = json.loads((d / "status.json").read_text())
        if not status or any(s.get("failing") or time.time() - s.get("ok_at", 0) > config.CALENDAR_MAX_AGE_S
                             for s in status.values()):
            return None
        first, last = now.date().isoformat(), (now + timedelta(days=config.CALENDAR_DAYS)).date().isoformat()
        out = []
        for f in sorted(d.glob("*.json")):
            if f.name == "status.json":
                continue
            for r in json.loads(f.read_text()).get("rows", []):
                if first <= r.get("day", "") <= last:
                    out.append({k: r.get(k) for k in ("day", "time", "end", "title", "all_day")})
        return sorted(out, key=lambda r: (r["day"], r["time"] or ""))
    except (OSError, ValueError, AttributeError):
        return None
