"""Phone push through Home Assistant (shared hacommon helper). Never raises."""
import os
import sys

from . import config

sys.path.insert(0, os.path.expanduser("~/.claude/skills/home-assistant"))
import hacommon  # noqa: E402


def notify(title, message, tag=None, url=None):
    """Returns an error string, or None on success. url = where a tap goes (clickAction)."""
    data = {k: v for k, v in (("tag", tag), ("clickAction", url), ("url", url)) if v}
    try:
        hacommon.ha_notify(message, title=title, data=data or None)
        return None
    except hacommon.HAError:
        return "HAError"
    except Exception as e:
        return type(e).__name__


def is_quiet(now):
    return now.hour >= config.QUIET_START_H or now.hour < config.QUIET_END_H
