"""python -m plancatcher run [--dry-run] [--since-hours N] [--fixture DIR] [--now ISO]

Run with the autochrome venv python and PYTHONPATH=<this repo> (docs/plan.md, Layout).
Exit 0 on a clean run (including nothing to do); non-zero with a one-line reason on stderr.
Logs hold counts, thread ids and plan titles only; never message text.
"""
import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import calendar, config, extract, invite, push, state as st, texts


class RunError(RuntimeError):
    pass


def pacific_now():
    return datetime.now(ZoneInfo(config.TZ)).replace(tzinfo=None, microsecond=0)


def load_fixture(d, marks):
    d = Path(d)
    threads = []
    for t in json.loads((d / "threads.json").read_text()):
        msgs = [dict(m, at=datetime.fromisoformat(m["at"]), sender="me" if m.get("outgoing") else t["name"])
                for m in t["messages"]]
        threads.append({"thread": {"id": t["id"], "name": t["name"]}, "messages": msgs})
    cal = json.loads((d / "calendar.json").read_text()) if (d / "calendar.json").exists() else []
    now = datetime.fromisoformat((d / "now.txt").read_text().strip()) if (d / "now.txt").exists() else None
    return {"threads": threads, "unread_skipped": 0, "failed": []}, cal, now


def texts_due(last_read, now):
    """True when a scheduled run should read texts: at night, once (a failed read is retried)."""
    return now.hour in config.READ_HOURS and not (
        last_read and now - datetime.fromisoformat(last_read) < timedelta(hours=config.READ_EVERY_H))


def read_live(marks, since_hours):
    sys.path.insert(0, str(texts.AUTOCHROME))
    from autochrome.cdp import connect
    try:
        with connect() as ctx:
            return texts.read_changed(ctx, marks, since_hours)
    except texts.TextsUnavailable as e:
        raise RunError(f"texts unavailable: {e}")


def when_str(start):
    return invite.when_text(start)


def plan_dict(p, description):
    return {"title": p["title"], "start": p["start"], "duration_min": p["duration_min"],
            "location": p["location"], "description": description}


def description(p):
    lines = [f"Who: {p['who']}"] if p["who"] else []
    if p["evidence"]:
        lines += ["", "From your texts:"] + [f"- {e}" for e in p["evidence"]]
    lines += ["", "From plan-catcher. Reply to this email to tell Claude it got this wrong."]
    return "\n".join(lines)


def send_push(S, now, title, message, tag, url, dry, out):
    """Quiet hours hold the push in state; returns True if sent or held."""
    if dry:
        out.append(f"push: {title} | {message}")
        return True
    if push.is_quiet(now):
        S["held"].append({"title": title, "message": message, "tag": tag, "url": url})
        return True
    err = push.notify(title, message, tag, url)
    if err:
        out.append(f"push failed: {err}")
    return not err


def run(args, out=None):
    out = [] if out is None else out
    S = st.load()
    now = pacific_now()
    counts = {"threads": 0, "unread_skipped": 0, "failed": 0, "plans": 0, "invites": 0, "pushes": 0}
    fixture_cal = fixture_now = None
    read = False
    if args.fixture:
        res, fixture_cal, fixture_now = load_fixture(args.fixture, S["marks"])
    elif args.read_texts or args.dry_run or texts_due(S.get("texts_read_at"), now):
        res = read_live(S["marks"], args.since_hours)
        read = True
    else:   # daytime: held pushes and reminders only, Messages is not touched
        res = {"threads": [], "unread_skipped": 0, "failed": []}
    if args.now or fixture_now:
        now = datetime.fromisoformat(args.now) if args.now else fixture_now
    today = now.date().isoformat()
    counts.update(threads=len(res["threads"]), unread_skipped=res["unread_skipped"], failed=len(res["failed"]))
    dry = args.dry_run

    if not dry and not push.is_quiet(now) and S["held"]:
        S["held"] = [h for h in S["held"] if push.notify(h["title"], h["message"], h["tag"], h["url"])]

    calrows = fixture_cal if args.fixture else calendar.rows(now)
    invited = [dict(uid=u, title=v["title"], start=v["start"]) for u, v in S["invited"].items()
               if not v.get("cancelled") and v["start"][:10] >= (now - timedelta(days=1)).date().isoformat()]
    handled = {t["thread"]["id"] for t in res["threads"]}
    error = None
    if res["threads"]:
        threads = [{"id": t["thread"]["id"], "name": t["thread"]["name"], "messages": t["messages"]}
                   for t in res["threads"]]
        plans = extract.extract(now, threads, calrows, invited)
        counts["plans"] = len(plans)
        sent = 0
        for i, p in enumerate(plans):
            if p["confidence"] < config.MIN_CONFIDENCE or p["on_calendar"]:
                continue
            same = [u for u, v in S["invited"].items() if v["thread"] == p["thread"]
                    and v["start"] == p["start"].isoformat() and not v.get("cancelled")]
            if same and not p["cancelled_uid"]:
                continue
            tag = None
            try:
                if p["cancelled_uid"]:
                    v = S["invited"][p["cancelled_uid"]]
                    out.append(f"cancelled: {v['title']}")
                    if send_push(S, now, "Looks cancelled", f"{v['title']}, {when_str(p['start'])}",
                                 f"plancatcher-{p['cancelled_uid']}", None, dry, out):
                        v["cancelled"] = True
                        counts["pushes"] += 1
                    continue
                if sent >= config.MAX_INVITES_PER_RUN or st.invites_today(S, today) >= config.MAX_INVITES_PER_DAY:
                    raise RunError("invite cap reached; nothing more sent")
                old = S["invited"].get(p["replaces_uid"]) if p["replaces_uid"] else None
                uid, seq = (p["replaces_uid"], old["sequence"] + 1) if old else (None, 0)
                pd = plan_dict(p, description(p))
                out.append(f"{'moved' if old else 'new'}: {p['title']}, {when_str(p['start'])}")
                if dry:
                    link, ids = invite.gcal_link(pd), {}
                    uid = uid or "dry-run"
                else:
                    r = invite.send_invite(pd, uid=uid, sequence=seq)
                    uid, link, ids = r["uid"], r["link"], {"message_id": r["message_id"], "thread_id": r["thread_id"]}
                    st.count_invite(S, today)
                sent += 1
                counts["invites"] += 1
                S["invited"][uid] = dict(
                    thread=p["thread"], title=p["title"], who=p["who"], kind=p["kind"],
                    start=p["start"].isoformat(), all_day=not isinstance(p["start"], datetime),
                    duration_min=p["duration_min"], location=p["location"], sequence=seq, link=link,
                    reminded=False, created=now.isoformat(timespec="minutes"), **ids)
                head = "Plan moved" if old else "Plan caught"
                if send_push(S, now, head, f"{p['title']}, {when_str(p['start'])}. Tap, then Save.",
                             f"plancatcher-{uid}", link, dry, out):
                    counts["pushes"] += 1
            except RunError as e:
                error = str(e)
                handled -= {q["thread"] for q in plans[i:]}
                break
            except Exception as e:
                handled.discard(p["thread"])
                error = f"{type(e).__name__} on thread {p['thread'][:6]}"
                out.append(f"error: {error}")
    # reminders (only for plans invited on an earlier run)
    for uid, v in S["invited"].items():
        if v.get("reminded") or v.get("cancelled") or v.get("all_day") or not v.get("link"):
            continue
        mins = (datetime.fromisoformat(v["start"]) - now).total_seconds() / 60
        if 0 <= mins <= config.REMINDER_WINDOW_MIN and v.get("created", "") < now.isoformat(timespec="minutes") \
                and not push.is_quiet(now):
            when = datetime.fromisoformat(v["start"])
            out.append(f"reminder: {v['title']}")
            if send_push(S, now, "Plan soon", f"In {round(mins)} min: {v['title']} ({when:%-I:%M %p})",
                         f"plancatcher-{uid}", v["link"], dry, out):
                counts["pushes"] += 1
                if not dry:
                    v["reminded"] = True
    if not dry:
        for tid in handled:
            S["marks"][tid] = now.isoformat(timespec="seconds")
        if read and not error and not res["failed"]:
            S["texts_read_at"] = now.isoformat(timespec="seconds")
        st.save(S)
        st.log_run(dict(at=now.isoformat(timespec="seconds"), error=error, read=read, **counts))
    out.append("counts: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    if error:
        raise RunError(error)
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(prog="plancatcher")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true", help="no mail, no push, no state write")
    r.add_argument("--read-texts", action="store_true", help="read texts now, whatever the hour")
    r.add_argument("--since-hours", type=int, default=config.FIRST_LOOKBACK_H)
    r.add_argument("--fixture", metavar="DIR", help="threads.json, calendar.json, now.txt instead of Chrome")
    r.add_argument("--now", help="ISO Pacific time (tests)")
    a = ap.parse_args(argv)
    out = []
    try:
        run(a, out)
        code = 0
    except Exception as e:
        code, reason = 1, " ".join(str(e).split())[:200] or type(e).__name__
        print(f"plancatcher: {reason}", file=sys.stderr)
    print("\n".join(out))
    return code


if __name__ == "__main__":
    sys.exit(main())
