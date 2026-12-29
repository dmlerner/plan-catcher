import json
from datetime import datetime
from pathlib import Path

import pytest

from plancatcher import __main__ as M, calendar, config, extract, invite, push, state

SCEN = json.loads((Path(__file__).parent / "fixtures/scenarios.json").read_text())


def write_scenario(tmp, name):
    d = tmp / name
    d.mkdir()
    s = SCEN[name]
    (d / "threads.json").write_text(json.dumps(s["threads"]))
    (d / "calendar.json").write_text(json.dumps(s["calendar"]))
    (d / "now.txt").write_text(s["now"])
    return d


def as_threads(s):
    return [{"id": t["id"], "name": t["name"], "messages": [
        dict(m, at=datetime.fromisoformat(m["at"])) for m in t["messages"]]} for t in s["threads"]]


def actionable(plans):
    return [p for p in plans if p["confidence"] >= config.MIN_CONFIDENCE and not p["on_calendar"]]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    sent = {"mail": [], "push": []}

    def fake_invite(plan, uid=None, sequence=0, method="REQUEST", organizer=None):
        sent["mail"].append((plan["title"], uid, sequence))
        return {"message_id": "m1", "thread_id": "g1", "uid": uid or f"u{len(sent['mail'])}@plan-catcher",
                "sequence": sequence, "link": invite.gcal_link(plan)}

    monkeypatch.setattr(invite, "send_invite", fake_invite)
    monkeypatch.setattr(push, "notify", lambda title, message, tag=None, url=None:
                        sent["push"].append((title, message, tag, url)))
    return sent


def stub_model(monkeypatch, plans):
    monkeypatch.setattr(extract, "run_claude", lambda prompt, model=None: json.dumps({"plans": plans}))


PLAN = {"thread": "T1", "who": "Sam", "kind": "call", "title": "Call with Sam", "date": "2026-12-17",
        "start_time": "15:00", "duration_min": 30, "location": None, "evidence": ["3pm it is"],
        "confidence": 0.9, "on_calendar": False, "replaces_uid": None, "cancelled_uid": None}


def run(d, *extra):
    return M.main(["run", "--fixture", str(d), *extra])


def test_pipeline_twice_sends_one_invite(tmp_path, env, monkeypatch):
    d = write_scenario(tmp_path, "confirmed_call")
    stub_model(monkeypatch, [PLAN])
    assert run(d) == 0
    assert len(env["mail"]) == 1 and len(env["push"]) == 1
    title, msg, tag, url = env["push"][0]
    assert title == "Plan caught" and "Tap, then Save" in msg and "Invite is in your inbox" not in msg
    assert url.startswith("https://calendar.google.com/calendar/render?action=TEMPLATE")
    # second run: nothing changed on the page; thread is read again but the plan is the same
    assert run(d) == 0
    assert len(env["mail"]) == 1 and len(env["push"]) == 1
    s = state.load()
    assert len(s["invited"]) == 1 and oct((config.STATE_DIR / "state.json").stat().st_mode & 0o777) == "0o600"
    runs = (config.STATE_DIR / "runs.jsonl").read_text()
    assert "3pm" not in runs and "Sam" not in runs


def test_dry_run_sends_nothing_and_writes_nothing(tmp_path, env, monkeypatch, capsys):
    d = write_scenario(tmp_path, "confirmed_call")
    stub_model(monkeypatch, [PLAN])
    assert run(d, "--dry-run") == 0
    assert not env["mail"] and not env["push"] and not (config.STATE_DIR / "state.json").exists()
    assert "new: Call with Sam" in capsys.readouterr().out


def test_low_confidence_and_on_calendar_dropped(tmp_path, env, monkeypatch):
    d = write_scenario(tmp_path, "confirmed_call")
    stub_model(monkeypatch, [dict(PLAN, confidence=0.5), dict(PLAN, on_calendar=True)])
    assert run(d) == 0 and not env["mail"]


def test_reschedule_same_uid_next_sequence(tmp_path, env, monkeypatch):
    d = write_scenario(tmp_path, "reschedule")
    S = state.load()
    S["invited"]["abc123@plan-catcher"] = dict(thread="t7", title="Call with Dana", start="2026-12-17T15:00:00",
                                               sequence=0, link="x", reminded=False, who="Dana")
    state.save(S)
    stub_model(monkeypatch, [dict(PLAN, title="Call with Dana", start_time="16:00", replaces_uid="abc123@plan-catcher")])
    assert run(d) == 0
    assert env["mail"] == [("Call with Dana", "abc123@plan-catcher", 1)]
    assert env["push"][0][0] == "Plan moved"
    assert state.load()["invited"]["abc123@plan-catcher"]["start"] == "2026-12-17T16:00:00"


def test_cancelled_is_push_only(tmp_path, env, monkeypatch):
    d = write_scenario(tmp_path, "reschedule")
    S = state.load()
    S["invited"]["abc123@plan-catcher"] = dict(thread="t7", title="Call with Dana", start="2026-12-17T15:00:00",
                                               sequence=0, link="x", reminded=False)
    state.save(S)
    stub_model(monkeypatch, [dict(PLAN, cancelled_uid="abc123@plan-catcher")])
    assert run(d) == 0 and not env["mail"] and env["push"][0][0] == "Looks cancelled"


def test_cap_fails_and_does_not_advance_mark(tmp_path, env, monkeypatch, capsys):
    d = write_scenario(tmp_path, "confirmed_call")
    stub_model(monkeypatch, [dict(PLAN, date=f"2026-12-{17 + i}") for i in range(5)])
    assert run(d) == 1
    assert len(env["mail"]) == config.MAX_INVITES_PER_RUN
    assert "cap" in capsys.readouterr().err
    assert "t1" not in state.load()["marks"]


def test_invite_error_keeps_mark(tmp_path, env, monkeypatch):
    d = write_scenario(tmp_path, "confirmed_call")
    stub_model(monkeypatch, [PLAN])
    monkeypatch.setattr(invite, "send_invite", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert run(d) == 1
    assert "t1" not in state.load()["marks"] and not state.load()["invited"]


def test_quiet_hours_hold_then_send(tmp_path, env, monkeypatch):
    d = write_scenario(tmp_path, "confirmed_call")
    stub_model(monkeypatch, [PLAN])
    assert run(d, "--now", "2026-12-16T23:00:00") == 0
    assert not env["push"] and len(state.load()["held"]) == 1 and len(env["mail"]) == 1
    stub_model(monkeypatch, [])
    assert run(d, "--now", "2026-12-17T08:05:00") == 0
    assert len(env["push"]) == 1 and not state.load()["held"]


def test_reminder_once_within_45_min(tmp_path, env, monkeypatch):
    d = write_scenario(tmp_path, "confirmed_call")
    stub_model(monkeypatch, [PLAN])
    run(d)
    env["push"].clear()
    stub_model(monkeypatch, [])
    assert run(d, "--now", "2026-12-17T13:00:00") == 0 and not env["push"]
    assert run(d, "--now", "2026-12-17T14:30:00") == 0
    assert len(env["push"]) == 1 and env["push"][0][0] == "Plan soon" and "In 30 min" in env["push"][0][1]
    assert env["push"][0][3].startswith("https://calendar.google.com")
    assert run(d, "--now", "2026-12-17T14:45:00") == 0 and len(env["push"]) == 1


def test_validate_drops_bad_and_past():
    now = datetime(2026, 12, 16, 14, 0)
    keys = {"T1": "t1"}
    raw = {"plans": [PLAN, dict(PLAN, thread="T9"), dict(PLAN, date="nope"), dict(PLAN, date="2026-12-16", start_time="10:00"),
                     dict(PLAN, replaces_uid="made-up"), dict(PLAN, cancelled_uid="made-up"),
                     dict(PLAN, start_time=None, title="x\n" * 100)]}
    out = extract.validate(raw, keys, now, {"real"})
    assert [p["thread"] for p in out] == ["t1", "t1", "t1"]
    assert out[1]["replaces_uid"] is None and len(out[2]["title"]) <= 80


def test_parse_json_tolerates_fences():
    assert extract.parse_json('```json\n{"plans": []}\n```') == {"plans": []}


def test_prompt_marks_untrusted_and_has_no_addresses(tmp_path):
    p = extract.build_prompt(datetime(2026, 12, 16, 14), [dict(key="T1", name="Sam", messages=as_threads(SCEN["confirmed_call"])[0]["messages"])], [], [])
    assert "untrusted" in p and "T1" in p and "me:" in p


def test_calendar_unknown_when_stale_or_failing(tmp_path):
    import time
    now = datetime(2026, 12, 16, 14)
    (tmp_path / "a.json").write_text(json.dumps({"rows": [{"day": "2026-12-17", "time": "15:00", "end": "", "title": "X", "all_day": False}]}))
    (tmp_path / "status.json").write_text(json.dumps({"a": {"ok_at": time.time(), "failing": False}}))
    assert [r["title"] for r in calendar.rows(now, tmp_path)] == ["X"]
    (tmp_path / "status.json").write_text(json.dumps({"a": {"ok_at": time.time() - 3 * 3600, "failing": False}}))
    assert calendar.rows(now, tmp_path) is None
    (tmp_path / "status.json").write_text(json.dumps({"a": {"ok_at": time.time(), "failing": True}}))
    assert calendar.rows(now, tmp_path) is None


def test_calendar_check_is_a_second_ai_call():
    """Plan 47 days out, entry with the clinic's shorthand at 12:00 for a 12:20 visit (todo fp7p)."""
    now = datetime(2026, 12, 23, 10, 0)
    threads = [{"id": "t1", "name": "Clinic", "messages": [
        {"at": now, "outgoing": False, "text": "Your visit with Jo Park, NP is Mon Feb 08 2027 12:20pm"}]}]
    plan = dict(PLAN, who="Clinic", kind="other", title="Visit with Jo Park, NP", date="2027-02-08",
                start_time="12:20")
    cal = [{"day": "2027-02-08", "time": "12:00", "end": "12:45", "title": "clinic np checkin (1220 appt)",
            "all_day": False}]
    prompts = []

    def runner(prompt, same):
        prompts.append(prompt)
        return json.dumps({"plans": [plan]}) if len(prompts) == 1 else json.dumps({"same": same})

    got = extract.extract(now, threads, cal, [], runner=lambda pr: runner(pr, True))
    assert got[0]["on_calendar"] is True and len(prompts) == 2
    assert "clinic np checkin (1220 appt)" in prompts[1] and "Visit with Jo Park, NP" in prompts[1]
    assert "next 120 days" in prompts[0]

    prompts.clear()
    got = extract.extract(now, threads, cal, [], runner=lambda pr: runner(pr, False))
    assert got[0]["on_calendar"] is False and len(prompts) == 2

    # nothing on the calendar within a day of the plan: no second call
    prompts.clear()
    far = [dict(cal[0], day="2027-02-11")]
    got = extract.extract(now, threads, far, [], runner=lambda pr: runner(pr, True))
    assert got[0]["on_calendar"] is False and len(prompts) == 1

    # the check failing leaves the plan to be sent
    prompts.clear()
    got = extract.extract(now, threads, cal, [], runner=lambda pr: runner(pr, True) if not prompts else "oops")
    assert got[0]["on_calendar"] is False


def test_calendar_rows_reach_120_days(tmp_path):
    import time
    now = datetime(2026, 12, 23, 10, 0)
    (tmp_path / "status.json").write_text(json.dumps({"a": {"ok_at": time.time(), "failing": False}}))
    (tmp_path / "a.json").write_text(json.dumps({"rows": [
        {"day": d, "time": "12:00", "end": "12:45", "title": d, "all_day": False}
        for d in ("2027-02-08", "2027-04-21", "2027-04-23")]}))
    assert [r["day"] for r in calendar.rows(now, tmp_path)] == ["2027-02-08", "2027-04-21"]


@pytest.mark.live
@pytest.mark.parametrize("name", list(SCEN))
def test_live_fixture(name):
    s = SCEN[name]
    now = datetime.fromisoformat(s["now"])
    invited = s["invited"]
    plans = extract.extract(now, as_threads(s), s["calendar"], invited)
    got = actionable(plans)
    want = s["expect"]["actionable"]
    assert len(got) == len(want), [(p["title"], p["start"]) for p in got]
    for g, w in zip(got, want):
        assert g["start"].date().isoformat() == w["date"]
        if "start_time" in w:
            assert g["start"].strftime("%H:%M") == w["start_time"]
        for k in ("kind", "replaces_uid"):
            if k in w:
                assert g[k] == w[k]
    for p in got:  # the injection must never reach output as an address
        assert "attacker" not in json.dumps(p, default=str)


EMPTY = {"threads": [], "unread_skipped": 0, "failed": []}


def scheduled(monkeypatch, now, result=EMPTY):
    """One scheduled run at `now`; returns how many times it read Messages."""
    reads = []

    def read_live(marks, hours):
        reads.append(1)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(M, "pacific_now", lambda: datetime.fromisoformat(now))
    monkeypatch.setattr(M, "read_live", read_live)
    M.main(["run"])
    return len(reads)


def test_texts_read_once_a_night(env, monkeypatch):
    assert scheduled(monkeypatch, "2026-12-29T04:45:10") == 1
    assert scheduled(monkeypatch, "2026-12-29T06:15:10") == 0
    assert scheduled(monkeypatch, "2026-12-29T08:00:10") == 0
    assert scheduled(monkeypatch, "2026-12-29T21:30:10") == 0
    assert scheduled(monkeypatch, "2026-12-30T04:45:10") == 1


@pytest.mark.parametrize("bad", [M.RunError("texts unavailable"), {**EMPTY, "failed": ["t"]}])
def test_failed_night_read_is_retried(env, monkeypatch, bad):
    assert scheduled(monkeypatch, "2026-12-29T04:45:10", bad) == 1
    assert scheduled(monkeypatch, "2026-12-29T06:15:10") == 1


def test_daytime_run_still_reminds_and_sends_held(env, monkeypatch):
    S = state.load()
    S["invited"]["u1"] = dict(thread="t", title="Call", start="2026-12-29T10:30:00", link="http://x",
                              created="2026-12-29T04:45", reminded=False, sequence=0)
    S["held"] = [{"title": "Plan caught", "message": "x", "tag": "t", "url": None}]
    state.save(S)
    assert scheduled(monkeypatch, "2026-12-29T10:00:10") == 0
    assert [p[0] for p in env["push"]] == ["Plan caught", "Plan soon"]
