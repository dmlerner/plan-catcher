import pytest

from plancatcher import push


def test_notify_builds_call(monkeypatch):
    calls = []
    monkeypatch.setattr(push.hacommon, "ha_notify", lambda *a, **k: calls.append((a, k)))
    assert push.notify("T", "M", tag="x", url="https://u") is None
    assert calls == [(("M",), {"title": "T", "data": {"tag": "x", "clickAction": "https://u", "url": "https://u"}})]
    calls.clear()
    assert push.notify("T", "M") is None
    assert calls == [(("M",), {"title": "T", "data": None})]


def test_notify_swallows_haerror_and_others(monkeypatch):
    def boom(*a, **k):
        raise push.hacommon.HAError(1)
    monkeypatch.setattr(push.hacommon, "ha_notify", boom)
    assert push.notify("T", "M") == "HAError"
    monkeypatch.setattr(push.hacommon, "ha_notify", lambda *a, **k: (_ for _ in ()).throw(ValueError()))
    assert push.notify("T", "M") == "ValueError"
