"""Build and mail a calendar invite to Alex only (stdlib only).

plan: dict with title, start (datetime, or date for all-day), duration_min (default 60),
location, description. The only ATTENDEE is Alex; build_ics raises on anything else.
"""
import json
import os
import re
import smtplib
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config

VTIMEZONE = (
    "BEGIN:VTIMEZONE\r\nTZID:America/Los_Angeles\r\nX-LIC-LOCATION:America/Los_Angeles\r\n"
    "BEGIN:DAYLIGHT\r\nTZOFFSETFROM:-0800\r\nTZOFFSETTO:-0700\r\nTZNAME:PDT\r\n"
    "DTSTART:19700308T020000\r\nRRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU\r\nEND:DAYLIGHT\r\n"
    "BEGIN:STANDARD\r\nTZOFFSETFROM:-0700\r\nTZOFFSETTO:-0800\r\nTZNAME:PST\r\n"
    "DTSTART:19701101T020000\r\nRRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU\r\nEND:STANDARD\r\n"
    "END:VTIMEZONE\r\n"
)


BS = chr(92)


def _esc(s):
    return (str(s).replace("\\", "\\\\").replace(";", BS + ";").replace(",", "\\,")
            .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n"))


def _fold(line):
    """RFC 5545 folding at 75 octets, without splitting a UTF-8 character."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur.decode())
            cur = b
        else:
            cur += b
    out.append(cur.decode())
    return "\r\n ".join(out)


def _check_addr(addr, allowed, what):
    addr = addr.strip().lower()
    if addr not in allowed:
        raise ValueError(f"refusing {what} address {addr!r}: not one of Alex's own")
    return addr


def build_ics(plan, uid=None, sequence=0, method="REQUEST", organizer=None, attendees=None):
    organizer = _check_addr(organizer or config.ORGANIZER, config.ORGANIZER_ALLOWED, "organizer")
    attendees = [_check_addr(a, (config.ALEX,), "attendee") for a in (attendees or [config.ALEX])]
    if method not in ("REQUEST", "CANCEL"):
        raise ValueError(f"bad method {method!r}")
    uid = uid or f"{uuid.uuid4()}@plan-catcher"
    start = plan["start"]
    tz = ZoneInfo(config.TZ)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if isinstance(start, datetime):
        start = start.astimezone(tz) if start.tzinfo else start.replace(tzinfo=tz)
        end = start + timedelta(minutes=plan.get("duration_min", 60))
        dt = [f"DTSTART;TZID={config.TZ}:{start:%Y%m%dT%H%M%S}", f"DTEND;TZID={config.TZ}:{end:%Y%m%dT%H%M%S}"]
        tzblock = VTIMEZONE
    elif isinstance(start, date):
        dt = [f"DTSTART;VALUE=DATE:{start:%Y%m%d}", f"DTEND;VALUE=DATE:{start + timedelta(days=1):%Y%m%d}"]
        tzblock = ""
    else:
        raise ValueError("plan['start'] must be a datetime or date")
    lines = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"SEQUENCE:{sequence}", *dt,
             f"SUMMARY:{_esc(plan['title'])}"]
    if plan.get("description"):
        lines.append(f"DESCRIPTION:{_esc(plan['description'])}")
    if plan.get("location"):
        lines.append(f"LOCATION:{_esc(plan['location'])}")
    lines.append(f"ORGANIZER;CN={config.ORGANIZER_NAME}:mailto:{organizer}")
    for a in attendees:
        lines.append(f"ATTENDEE;CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{a}")
    lines.append("STATUS:CANCELLED" if method == "CANCEL" else "STATUS:CONFIRMED")
    lines += ["TRANSP:OPAQUE", "END:VEVENT"]
    head = f"BEGIN:VCALENDAR\r\nPRODID:-//plan-catcher//EN\r\nVERSION:2.0\r\nCALSCALE:GREGORIAN\r\nMETHOD:{method}\r\n"
    return head + tzblock + "".join(_fold(l) + "\r\n" for l in lines) + "END:VCALENDAR\r\n"


def _local(start):
    """A datetime as Pacific wall time (naive is already Pacific); a date unchanged."""
    if isinstance(start, datetime) and start.tzinfo:
        return start.astimezone(ZoneInfo(config.TZ)).replace(tzinfo=None)
    return start


def when_text(start):
    start = _local(start)
    return f"{start:%a %b %-d, %-I:%M %p}" if isinstance(start, datetime) else f"{start:%a %b %-d} (all day)"


def gcal_link(plan):
    """Prefilled Google Calendar link (fallback when no RSVP card shows)."""
    from urllib.parse import quote
    start = _local(plan["start"])
    if isinstance(start, datetime):
        end = start + timedelta(minutes=plan.get("duration_min", 60))
        dates = f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}"
    else:
        dates = f"{start:%Y%m%d}/{start + timedelta(days=1):%Y%m%d}"
    q = f"action=TEMPLATE&text={quote(plan['title'])}&dates={dates}&ctz={config.TZ}"
    if plan.get("description"):
        q += f"&details={quote(plan['description'])}"
    if plan.get("location"):
        q += f"&location={quote(plan['location'])}"
    return "https://calendar.google.com/calendar/render?" + q


def body_text(plan):
    when = when_text(plan["start"])
    return f"{plan['title']}\n{when}\n" + (f"{plan['location']}\n" if plan.get("location") else "") + \
        (f"\n{plan['description']}\n" if plan.get("description") else "") + \
        f"\nAdd to calendar (one tap, then Save):\n{gcal_link(plan)}\n"


def send_gmail(subject, body, ics, to=config.ALEX):
    """Run `gmail send --ics`; returns (message_id, thread_id). Raises on refusal or failure."""
    if to.lower() != config.ALEX:
        raise ValueError("invites go to Alex only")
    with tempfile.TemporaryDirectory() as d:
        b, f = Path(d) / "body.txt", Path(d) / "invite.ics"
        b.write_text(body)
        f.write_text(ics, newline="")
        r = subprocess.run([str(Path(config.GMAIL).expanduser()), "send", "--to", to, "--subject", subject,
                            "--body-file", str(b), "--ics", str(f)], capture_output=True, text=True)
    m = re.search(r"sent (\S+) thread (\S+)", r.stdout)
    if r.returncode or not m:
        raise RuntimeError(f"gmail send failed ({r.returncode}): {(r.stderr or r.stdout)[:300]}")
    return m.group(1), m.group(2)


def _log_send(subject, msgid):
    """Find the delivered mail in Alex's Gmail and log it like a gmail-skill send, so magic-todo files
    his reply as a task. Best effort: returns (message_id, thread_id), or ("", "")."""
    try:
        for wait in (3, 7, 15):
            time.sleep(wait)
            r = subprocess.run([str(Path(config.GMAIL).expanduser()), "search", f"rfc822msgid:{msgid.strip('<>')}"],
                               capture_output=True, text=True, timeout=60)
            m = re.search(r"^(\S+)  thread (\S+)", r.stdout, re.M)
            if m:
                entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "job": None, "action": "sent",
                         "to": [config.ALEX], "subject": subject[:200], "reason": "", "id": m.group(1),
                         "thread": m.group(2), "cwd": os.getcwd(), "task": ""}
                with open(config.GMAIL_LOG, "a") as f:
                    f.write(json.dumps(entry) + "\n")
                return m.group(1), m.group(2)
    except (OSError, subprocess.SubprocessError):
        pass
    return "", ""


def send_smtp(subject, body, ics, method="REQUEST"):
    """Mail from config.BOT to Alex, and only Alex. Returns (message_id, thread_id) as Gmail knows them."""
    cred = json.loads(config.SMTP_CONFIG.read_text())
    if cred["user"].lower() != config.BOT:
        raise ValueError("smtp user is not the bot account")
    msg = EmailMessage()
    msg["From"] = f"{config.ORGANIZER_NAME} <{config.BOT}>"
    msg["To"] = config.ALEX
    msg["Reply-To"] = config.ALEX   # his reply stays in his own mailbox
    msg["Subject"] = subject
    msg["Message-ID"] = msgid = make_msgid(domain="plan-catcher")
    msg.set_content(f"{body.rstrip()}\n\n-- \n{config.REPLY_FOOTER}\n")
    msg.add_alternative(ics, subtype="calendar", params={"method": method})
    msg.add_attachment(ics.encode(), maintype="application", subtype="ics", filename="invite.ics")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(cred["user"], cred["app_password"])
        s.send_message(msg, from_addr=config.BOT, to_addrs=[config.ALEX])
    return _log_send(subject, msgid)


def send_invite(plan, uid=None, sequence=0, method="REQUEST", organizer=None):
    """Mail the invite (from the bot account; the gmail skill if that fails).
    Returns dict(message_id, thread_id, uid, sequence, link)."""
    uid = uid or f"{uuid.uuid4()}@plan-catcher"
    prefix = "Cancelled" if method == "CANCEL" else "Moved" if sequence else "Plan caught"
    subject = f"{prefix}: {plan['title']}, {when_text(plan['start'])}"
    try:
        ics = build_ics(plan, uid, sequence, method, organizer)
        mid, tid = send_smtp(subject, body_text(plan), ics, method)
    except (OSError, KeyError, smtplib.SMTPException, json.JSONDecodeError) as e:
        print(f"bot send failed ({type(e).__name__}); using the gmail skill", file=sys.stderr)
        ics = build_ics(plan, uid, sequence, method, organizer or config.ORGANIZER_FALLBACK)
        mid, tid = send_gmail(subject, body_text(plan), ics)
    return {"message_id": mid, "thread_id": tid, "uid": uid, "sequence": sequence, "link": gcal_link(plan)}
