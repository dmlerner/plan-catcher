import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "devtools/automation-chrome"))
from plancatcher import texts as T

NOW = datetime(2026, 12, 16, 11, 0)   # a Wednesday


def test_when_labels():
    assert T.parse_when("8 min", NOW) == (datetime(2026, 12, 16, 10, 52), True)
    assert T.parse_when("10:21 AM", NOW) == (datetime(2026, 12, 16, 10, 21), True)
    assert T.parse_when("12:05 AM", NOW)[0] == datetime(2026, 12, 16, 0, 5)
    assert T.parse_when("Tue", NOW) == (datetime(2026, 12, 15), False)
    assert T.parse_when("Wed", NOW) == (datetime(2026, 12, 9), False)
    assert T.parse_when("Dec 9", NOW) == (datetime(2026, 12, 9), False)
    assert T.parse_when("Dec 30", NOW)[0] == datetime(2025, 12, 30)


def test_label_time():
    assert T.parse_label_time("hi. Sent Dec 14, 2026 at 10:21 AM. Delivered.") == datetime(2026, 12, 14, 10, 21)
    assert T.parse_label_time("x Received on December 6, 2026 at 9:24 PM.") == datetime(2026, 12, 6, 21, 24)
    assert T.parse_label_time("no stamp") is None


def test_person_filter():
    assert T.is_person("Cam") and T.is_person("Primary Clinic")
    assert not T.is_person("22395") and not T.is_person("(555) 010-2636") and not T.is_person("")


def row(i, name, when, unread=False, muted=False):
    return {"href": f"/web/conversations/{i}", "name": name, "when": when,
            "unread": "true" if unread else "false", "muted": "true" if muted else "false"}


def test_select_changed():
    rows = [row("a", "Cam", "8 min"), row("b", "Dee", "Tue"), row("c", "Eve", "Dec 9"),
            row("d", "Fay", "9:00 AM", unread=True), row("e", "Gus", "9:00 AM", muted=True),
            row("f", "12345", "9:00 AM"), row("g", "Hal", "9:00 AM"), row("h", "Ian", "weird")]
    ts = T._rows_to_threads(rows, NOW)
    got, unread = T.select_changed(ts, {"g": datetime(2026, 12, 16, 10, 0)}, 48, NOW)
    assert [t["id"] for t in got] == ["a", "b"]    # c too old, g already read after its last text
    assert unread == 1
    got, _ = T.select_changed(ts, {"a": datetime(2026, 12, 16, 10, 52)}, 48, NOW)
    assert "a" in [t["id"] for t in got]           # within a minute of the mark: changed
    got, _ = T.select_changed(ts, {"a": datetime(2026, 12, 16, 10, 55)}, 48, NOW)
    assert "a" not in [t["id"] for t in got]


def test_refuses_unread():
    import pytest
    with pytest.raises(ValueError):
        T.read_thread(None, {"id": "x", "name": "n", "unread": True})


def test_unrenderable_pane():
    url = "https://messages.google.com/web/conversations/abc"
    assert T.is_unrenderable({"pane": True, "msgs": 0}, url, "abc")
    assert not T.is_unrenderable({"pane": True, "msgs": 2}, url, "abc")
    assert not T.is_unrenderable({"pane": False, "msgs": 0}, url, "abc")       # no pane: real failure
    assert not T.is_unrenderable({"pane": True, "msgs": 0}, "https://messages.google.com/web/conversations", "abc")
