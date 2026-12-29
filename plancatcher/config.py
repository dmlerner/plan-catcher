"""Plan-catcher settings. Organizer default is set by the invite spike (docs/plan.md, Route 2)."""
ALEX = "you@example.com"
# Addresses an invite's ORGANIZER may use: only ones that reach Alex alone.
ORGANIZER_ALLOWED = (
    "you@example.com",
    "you+plancatcher@example.com",
    "you.bot@example.com",   # Alex's second account
)
# Invites are sent by SMTP from BOT so Gmail shows its Yes/No/Maybe card (a self-sent invite gets none).
# Organizer of the gmail-skill fallback is ORGANIZER_FALLBACK.
BOT = "you.bot@example.com"
ORGANIZER = BOT
ORGANIZER_FALLBACK = "you+plancatcher@example.com"
ORGANIZER_NAME = "Plan Catcher"
TZ = "America/Los_Angeles"
GMAIL = "~/.claude/skills/gmail/gmail"
REPLY_FOOTER = "Reply to this email to hand Claude a follow-up."

# Decisions table (docs/plan.md). Change numbers here, not in the code.
import os
from pathlib import Path

MODEL = "sonnet"   # Haiku missed agreed plans and misread zones (PCAT-8qywcy)
FIRST_LOOKBACK_H = 48
CONTEXT_H = 72
# Texts are read once a night: loading Messages for Web takes it away from Alex's own browser (todo yeej).
READ_HOURS = range(0, 8)   # Pacific hours in which a scheduled run may read texts
READ_EVERY_H = 12          # ... unless a read this recent succeeded (so the 06:15 run is only a retry)
MIN_CONFIDENCE = 0.7
MAX_INVITES_PER_RUN = 4
MAX_INVITES_PER_DAY = 10
REMINDER_WINDOW_MIN = 45
QUIET_START_H = 22   # no pushes from 22:00 ...
QUIET_END_H = 8      # ... until 08:00 (held, sent on the first run after)
CALENDAR_DAYS = 120   # = magic-todo calevents WINDOW ahead; a plan 47 days out was missed at 30 (todo fp7p)
CALENDAR_MAX_AGE_S = 2 * 3600
CALENDAR_DIR = Path.home() / ".local/share/magic-todo/calendar"
SMTP_CONFIG = Path.home() / ".config/plan-catcher/smtp.json"   # {"user", "app_password"}, 0600
GMAIL_LOG = Path.home() / ".local/state/gmail-guard/gmail-guard.jsonl"
STATE_DIR = Path(os.environ.get("PLANCATCHER_STATE_DIR") or Path.home() / ".local/state/plan-catcher")
DEFAULT_DURATION = {"call": 30, "meetup": 60, "other": 60}
