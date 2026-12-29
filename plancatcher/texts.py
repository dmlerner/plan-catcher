"""Read-only reader for Google Messages for Web (automation Chrome, CDP :9333).

Hard rules (CLAUDE.md): only goto / evaluate / scrollTop; never open a row that is unread
(that marks it read on his phone); one Messages tab only (otp._messages_page reuses it);
always return the tab to /web/conversations; no message text in logs or errors.

Run with the autochrome venv:
  PYTHONPATH=<this repo> life/devtools/automation-chrome/venv/bin/python -m plancatcher.texts --list
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = "https://messages.google.com"
LIST_URL = BASE + "/web/conversations"
STATE_DIR = Path.home() / ".local/state/plan-catcher"
AUTOCHROME = Path(__file__).resolve().parents[3] / "devtools/automation-chrome"

MAX_MESSAGES = 60
LOOKBACK_H = 72

_ROWS_JS = r"""
() => Array.from(document.querySelectorAll('mws-conversation-list-item')).map(it => {
  const t = (it.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
  const a = it.querySelector('a.list-item');
  return {href: a ? a.getAttribute('href') : '', name: t[0] || '', when: t[t.length - 1] || '',
          unread: a ? a.getAttribute('data-e2e-is-unread') : '', muted: a ? a.getAttribute('data-e2e-is-muted') : ''};
})
"""

_MSGS_JS = r"""
() => Array.from(document.querySelectorAll('mws-message-wrapper')).map(w => {
  const t = w.querySelector('.text-msg-content');
  const l = w.querySelector('[aria-label]');
  return {id: w.getAttribute('msg-id') || '', out: w.getAttribute('is-outgoing') === 'true',
          label: l ? l.getAttribute('aria-label') : '', text: t ? (t.innerText || '') : ''};
})
"""

_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


class TextsUnavailable(RuntimeError):
    """Messages for Web is not usable (unpaired, sign-in page, Chrome down); str() is the reason."""


def _clock(s: str):
    m = re.match(r"^(\d{1,2}):(\d{2})\s*([ap])m$", s.replace(" ", " ").strip().lower().replace(" ", ""))
    if not m:
        return None
    h = int(m.group(1)) % 12 + (12 if m.group(3) == "p" else 0)
    return h, int(m.group(2))


def parse_when(label: str, now: datetime | None = None):
    """Conversation-list time label -> (datetime, precise). Relative and clock labels are precise
    to the minute; weekday and date labels only to the day (the datetime is that day's midnight)."""
    now = now or datetime.now()
    l = label.replace(" ", " ").strip().lower()
    if l in ("now", "just now"):
        return now.replace(second=0, microsecond=0), True
    m = re.match(r"^(\d+)\s*(min|mins|m|hr|hrs|h)\b", l)
    if m:
        n = int(m.group(1))
        d = timedelta(minutes=n) if m.group(2).startswith("m") else timedelta(hours=n)
        return (now - d).replace(second=0, microsecond=0), True
    c = _clock(l)
    if c:
        return now.replace(hour=c[0], minute=c[1], second=0, microsecond=0), True
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if l == "yesterday":
        return midnight - timedelta(days=1), False
    if l[:3] in _WEEKDAYS and len(l) <= 9:
        back = (now.weekday() - _WEEKDAYS.index(l[:3])) % 7 or 7   # most recent such day, not today
        return midnight - timedelta(days=back), False
    m = re.match(r"^([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?$", l)
    if m and m.group(1) in _MONTHS:
        year = int(m.group(3)) if m.group(3) else now.year
        d = datetime(year, _MONTHS[m.group(1)], int(m.group(2)))
        if not m.group(3) and d > now:
            d = d.replace(year=year - 1)
        return d, False
    raise ValueError(f"unrecognised time label shape ({len(label)} chars)")


_STAMP = re.compile(r"(?:Sent|Received)\s+(?:on\s+)?(?:[A-Za-z]+,?\s+)?([A-Za-z]{3})[A-Za-z]*\.?\s+(\d{1,2}),?\s+(\d{4})"
                    r"\s+at\s+(\d{1,2}:\d{2})\s*([AaPp][Mm])")


def parse_label_time(label: str):
    """Full timestamp from a message's aria-label ('... Sent <Month> <D>, <YYYY> at H:MM AM. ...')."""
    m = _STAMP.search(label.replace(" ", " "))
    if not m or m.group(1).lower() not in _MONTHS:
        return None
    c = _clock(m.group(4) + m.group(5))
    return datetime(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)), c[0], c[1])


class NotRenderable(RuntimeError):
    """The conversation pane stays empty (spinner, no mws-message-wrapper): a thread Messages for Web
    cannot show. Skipped, not failed."""


_PANE_JS = "() => ({pane: !!document.querySelector('mw-conversation-container'), msgs: document.querySelectorAll('mws-message-wrapper').length})"


def is_unrenderable(pane, url, thread_id_) -> bool:
    """pane = _PANE_JS result. True when we are still on the thread's URL with an empty conversation pane."""
    return bool(pane and pane.get("pane") and not pane.get("msgs") and thread_id_ in (url or ""))


def is_person(name: str) -> bool:
    """False for short codes, bare numbers and names with no letters."""
    return bool(re.search(r"[^\W\d_]", name or ""))


def thread_id(href: str) -> str:
    return href.rstrip("/").rsplit("/", 1)[-1]


def _rows_to_threads(rows, now=None):
    out = []
    for r in rows:
        try:
            when, precise = parse_when(r["when"], now)
        except ValueError:
            when, precise = None, False
        out.append({"id": thread_id(r["href"]), "name": r["name"].strip(), "when": when, "precise": precise,
                    "unread": r["unread"] == "true", "muted": r["muted"] == "true"})
    return out


def _latest(t):
    """Newest instant the row's label allows (end of day for day-granular labels)."""
    w = t["when"]
    return w if t["precise"] else w + timedelta(days=1) - timedelta(seconds=1)


def select_changed(threads, marks, lookback_hours=48, now=None):
    """(to_read, unread_skipped_count). marks: thread id -> datetime (or ISO str) of its last read.
    Changed = row newer than its mark (a minute of slack: the label is minute-precise), or, with no
    mark, inside the lookback. Unread, muted, non-person and undated rows are never read."""
    now = now or datetime.now()
    to_read, unread = [], 0
    for t in threads:
        if t["when"] is None or t["muted"] or not is_person(t["name"]):
            continue
        mark = marks.get(t["id"])
        if isinstance(mark, str):
            mark = datetime.fromisoformat(mark)
        newer = (_latest(t) > mark - timedelta(minutes=1)) if mark else (_latest(t) >= now - timedelta(hours=lookback_hours))
        if not newer:
            continue
        if t["unread"]:
            unread += 1
            continue
        to_read.append(t)
    return to_read, unread


def _unavailable(ctx):
    from autochrome.auth import otp
    items, why = otp._probe(ctx)
    if items is None:
        raise TextsUnavailable(why)


def list_threads(ctx):
    """One dict per conversation row: id, name, when (datetime), precise, unread, muted. No snippet."""
    _unavailable(ctx)
    from autochrome.auth import otp
    page = otp._messages_page(ctx)
    page.wait_for_selector("mws-conversation-list-item", timeout=15000)
    return _rows_to_threads(page.evaluate(_ROWS_JS) or [])


def _to_messages(raw, name):
    out = []
    for r in raw:
        at = parse_label_time(r["label"])
        out.append({"id": r["id"], "outgoing": r["out"], "sender": "me" if r["out"] else name,
                    "at": at, "text": r["text"]})
    return out


def read_thread(ctx, thread, since=None, max_messages=MAX_MESSAGES):
    """Messages of one already-read thread, oldest first, newer than `since` (default 72 h).
    Refuses an unread thread. The tab is always sent back to the list."""
    if thread.get("unread"):
        raise ValueError("refusing to open an unread thread")
    from autochrome.auth import otp
    since = since or datetime.now() - timedelta(hours=LOOKBACK_H)
    page = otp._messages_page(ctx)
    try:
        page.goto(f"{BASE}/web/conversations/{thread['id']}", wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("mws-message-wrapper", timeout=20000)
        except Exception:
            if is_unrenderable(page.evaluate(_PANE_JS), page.url, thread["id"]):
                raise NotRenderable("empty conversation pane") from None
            raise
        msgs, still = [], 0
        for _ in range(40):
            msgs = _to_messages(page.evaluate(_MSGS_JS) or [], thread["name"])
            oldest = next((m["at"] for m in msgs if m["at"]), None)
            if len(msgs) >= max_messages or (oldest and oldest < since):
                break
            n = len(msgs)
            page.evaluate("() => { const e = document.querySelector('mws-bottom-anchored'); if (e) e.scrollTop = 0; }")
            page.wait_for_timeout(800)
            still = still + 1 if len(page.evaluate(_MSGS_JS) or []) == n else 0
            if still >= 2:
                break
        msgs = [m for m in msgs if m["at"] is None or m["at"] >= since]
        return msgs[-max_messages:]
    finally:
        try:
            page.goto(LIST_URL, wait_until="domcontentloaded", timeout=45000)
        except Exception:
            pass


def read_changed(ctx, marks, lookback_hours=48, context_hours=LOOKBACK_H):
    """Read every changed, person, unmuted, read thread. Returns
    {"threads": [{"thread": row, "messages": [...]}], "unread_skipped": int, "failed": [id, ...],
    "unrenderable": [id, ...]}."""
    threads = list_threads(ctx)
    to_read, unread = select_changed(threads, marks, lookback_hours)
    since = datetime.now() - timedelta(hours=context_hours)
    out, failed, skipped = [], [], []
    for t in to_read:
        try:
            out.append({"thread": t, "messages": read_thread(ctx, t, since)})
        except NotRenderable:
            skipped.append(t["id"])
        except Exception:
            failed.append(t["id"])
    return {"threads": out, "unread_skipped": unread, "failed": failed,
            "unrenderable": skipped}


def _safe_out(path: str) -> Path:
    p = Path(path).expanduser().resolve()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_DIR.resolve() not in p.parents:
        raise SystemExit(f"--out must be under {STATE_DIR}")
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list", action="store_true", help="counts and times only")
    ap.add_argument("--dump", metavar="ID", help="read one already-read thread")
    ap.add_argument("--out", help="file under ~/.local/state/plan-catcher/ (chmod 600)")
    a = ap.parse_args(argv)
    if a.dump and not a.out:
        ap.error("--dump needs --out")
    out = _safe_out(a.out) if a.out else None
    sys.path.insert(0, str(AUTOCHROME))
    from autochrome.cdp import connect
    try:
        with connect() as ctx:
            if a.list:
                ts = list_threads(ctx)
                print(f"{len(ts)} conversations: {sum(t['unread'] for t in ts)} unread, "
                      f"{sum(t['muted'] for t in ts)} muted, {sum(not is_person(t['name']) for t in ts)} non-person")
                for t in ts:
                    print(f"{t['id'][:6]}  {t['when'].isoformat(timespec='minutes') if t['when'] else '?'}"
                          f"{'' if t['precise'] else ' (day)'}{'  UNREAD' if t['unread'] else ''}")
            if a.dump:
                t = next((x for x in list_threads(ctx) if x["id"] == a.dump), None)
                if t is None:
                    print("thread not in the list", file=sys.stderr)
                    return 3
                if t["unread"]:
                    print("thread is unread: not opening it", file=sys.stderr)
                    return 4
                msgs = read_thread(ctx, t)
                fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump([{**m, "at": m["at"].isoformat() if m["at"] else None} for m in msgs], f)
                os.chmod(out, 0o600)
                dated = [m["at"] for m in msgs if m["at"]]
                print(f"{len(msgs)} messages ({sum(m['outgoing'] for m in msgs)} outgoing), "
                      f"{len(dated)} dated, {min(dated).isoformat(timespec='minutes') if dated else '-'} .. "
                      f"{max(dated).isoformat(timespec='minutes') if dated else '-'} -> {out}")
    except TextsUnavailable as e:
        print(f"Messages for Web unavailable: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
