import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from plancatcher import config, invite  # noqa: E402

@pytest.fixture(autouse=True)
def no_real_mail(monkeypatch, tmp_path):
    """No test may reach SMTP or the real send log: by default there is no bot credential."""
    monkeypatch.setattr(config, "SMTP_CONFIG", tmp_path / "smtp.json")
    monkeypatch.setattr(config, "GMAIL_LOG", tmp_path / "guard.jsonl")
    monkeypatch.setattr(invite.time, "sleep", lambda s: None)


P = {"title": "Call with Sam", "start": datetime(2026, 12, 23, 12, 0), "duration_min": 30,
     "description": "agreed by text; a, b; c", "location": "Phone"}


def test_timed():
    s = invite.build_ics(P, uid="u@plan-catcher")
    assert "METHOD:REQUEST" in s and "BEGIN:VTIMEZONE" in s
    assert "DTSTART;TZID=America/Los_Angeles:20261223T120000" in s and "DTEND;TZID=America/Los_Angeles:20261223T123000" in s
    assert s.count("ATTENDEE") == 1 and "mailto:you@example.com" in s
    BS = chr(92)
    assert "a" + BS + ", b" + BS + "; c" in s and "SEQUENCE:0" in s and s.endswith("END:VCALENDAR\r\n")


def test_all_day_and_cancel():
    s = invite.build_ics({"title": "Trip", "start": date(2026, 12, 24)}, uid="u", sequence=2, method="CANCEL")
    assert "DTSTART;VALUE=DATE:20261224" in s and "DTEND;VALUE=DATE:20261225" in s
    assert "METHOD:CANCEL" in s and "SEQUENCE:2" in s and "STATUS:CANCELLED" in s and "VTIMEZONE" not in s


def test_refuses_other_addresses():
    with pytest.raises(ValueError):
        invite.build_ics(P, attendees=["friend@example.com"])
    with pytest.raises(ValueError):
        invite.build_ics(P, attendees=["you@example.com", "friend@example.com"])
    with pytest.raises(ValueError):
        invite.build_ics(P, organizer="friend@example.com")
    with pytest.raises(ValueError):
        invite.send_gmail("s", "b", "x", to="friend@example.com")


def test_fold_lines_short_and_utf8():
    s = invite.build_ics({**P, "description": "é" * 200})
    assert all(len(l.encode()) <= 75 for l in s.split("\r\n"))


def test_send_invite_calls_gmail_with_ics():
    out = mock.Mock(returncode=0, stdout="sent 19abc thread 19def\n", stderr="")
    with mock.patch("subprocess.run", return_value=out) as run:
        r = invite.send_invite(P, uid="u@plan-catcher")
    cmd = run.call_args[0][0]
    assert cmd[1] == "send" and "--ics" in cmd and cmd[cmd.index("--to") + 1] == "you@example.com"
    assert r["message_id"] == "19abc" and r["thread_id"] == "19def" and "calendar.google.com" in r["link"]


def test_body_has_calendar_link_fallback():
    assert "calendar.google.com/calendar/render?action=TEMPLATE" in invite.body_text(P)


def test_subject_and_pacific_conversion():
    out = mock.Mock(returncode=0, stdout="sent 19abc thread 19def\n", stderr="")
    utc = {**P, "start": datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)}
    with mock.patch("subprocess.run", return_value=out) as run:
        r = invite.send_invite(utc, uid="u@plan-catcher")
    cmd = run.call_args[0][0]
    assert cmd[cmd.index("--subject") + 1] == "Plan caught: Call with Sam, Wed Dec 23, 12:00 PM"
    assert "dates=20261223T120000/20261223T123000" in r["link"]


def test_bot_send_goes_only_to_alex_and_is_logged():
    config.SMTP_CONFIG.write_text(json.dumps({"user": config.BOT, "app_password": "fake"}))
    found = mock.Mock(returncode=0, stdout="19abc  thread 19def  Wed\n", stderr="")
    with mock.patch("smtplib.SMTP_SSL") as smtp, mock.patch("subprocess.run", return_value=found) as run:
        r = invite.send_invite(P, uid="u@plan-catcher")
    s = smtp.return_value.__enter__.return_value
    msg = s.send_message.call_args[0][0]
    assert s.send_message.call_args[1]["to_addrs"] == [config.ALEX]
    assert msg["To"] == config.ALEX and msg["Reply-To"] == config.ALEX and config.BOT in msg["From"]
    assert "text/calendar" in [p.get_content_type() for p in msg.walk()]
    assert run.call_args[0][0][1] == "search"
    assert (r["message_id"], r["thread_id"]) == ("19abc", "19def")
    assert json.loads(config.GMAIL_LOG.read_text())["thread"] == "19def"


def test_bot_failure_falls_back_to_gmail_skill():
    config.SMTP_CONFIG.write_text(json.dumps({"user": config.BOT, "app_password": "fake"}))
    out = mock.Mock(returncode=0, stdout="sent 19abc thread 19def\n", stderr="")
    with mock.patch("smtplib.SMTP_SSL", side_effect=OSError), mock.patch("subprocess.run", return_value=out) as run:
        invite.send_invite(P, uid="u@plan-catcher")
    assert run.call_args[0][0][1] == "send"
