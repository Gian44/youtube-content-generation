"""Workflow gate for a once-a-day pipeline (standard library only, runs before any install).

GitHub starts scheduled runs hours late and now and then not at all (2026-12-01: the 08:23 sleep-on-facts and the
10:17 block-quest triggers had not started 16 hours later, and no video was made that day), so a daily workflow is
triggered several times a day and every trigger asks this gate first. A scheduled trigger goes on only when it is
``--from-hour`` UTC or later and the ledger has no row of ``--kind`` dated today; the first one through makes the
day's video and the rest end in seconds. Manual runs always go on (the pipeline keeps its own same-day guard).
The gate job checks out the branch head, so a trigger that queued behind a running one sees that run's row.

    python3 cloud/common/daygate.py --ledger cloud/sleep-on-facts/ledger.json --kind video --from-hour 8

``--min-age-hours N`` asks by age instead of by date (Doodle Why, 2026-12-03: its triggers started 20 to 22 hours
late, so "today" is the wrong question): a scheduled trigger goes on only when the newest row of ``--kind`` was
written N hours ago or longer (its ``at`` time; none yet: go).

    python3 cloud/common/daygate.py --ledger cloud/doodle-explainer/ledger.json --kind short --min-age-hours 20

Prints the reason and writes ``go=true|false`` to $GITHUB_OUTPUT.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path


def load_rows(path: str | Path) -> list[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def newest(rows: list[dict], kind: str) -> datetime | None:
    """When the newest row of ``kind`` was written (``at``; a row without it: noon UTC of its date)."""
    best = None
    for r in rows:
        if r.get("kind", "video") != kind:
            continue
        try:
            t = datetime.fromisoformat(str(r.get("at") or f"{r.get('date')}T12:00:00Z").replace("Z", "+00:00"))
        except ValueError:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        if best is None or t > best:
            best = t
    return best


def hold(rows: list[dict], *, kind: str, from_hour: int, now: datetime | None = None, scheduled: bool = True,
         min_age_hours: float | None = None) -> str | None:
    """Why this trigger makes nothing, or None when it should make today's video. A row without ``kind`` is a
    ``video`` row (the sleep-on-facts ledger writes the kind only on marathons)."""
    if not scheduled:
        return None
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if now.hour < from_hour:
        return f"before {from_hour:02d}:00 UTC (today's {kind} is made by a later trigger)"
    if min_age_hours is not None:
        last = newest(rows, kind)
        if last is not None and now - last < timedelta(hours=min_age_hours):
            age = (now - last).total_seconds() / 3600
            return f"the last {kind} is {age:.1f} h old, under {min_age_hours:g} h (a later trigger makes the next one)"
        return None
    today = now.strftime("%Y-%m-%d")
    for r in rows:
        if str(r.get("date")) == today and r.get("kind", "video") == kind:
            return f"today's {kind} is already in the ledger ({r.get('video_id')})"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--kind", default="video")
    ap.add_argument("--from-hour", type=int, default=0)
    ap.add_argument("--min-age-hours", type=float, default=None)
    a = ap.parse_args(argv)
    scheduled = os.environ.get("GITHUB_EVENT_NAME", "") == "schedule"
    why = hold(load_rows(a.ledger), kind=a.kind, from_hour=a.from_hour, scheduled=scheduled, min_age_hours=a.min_age_hours)
    word = "today's" if a.min_age_hours is None else "the next"
    print(f"::notice title=nothing to do::{why}" if why else f"go: {word} {a.kind} is due", flush=True)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"go={'false' if why else 'true'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
