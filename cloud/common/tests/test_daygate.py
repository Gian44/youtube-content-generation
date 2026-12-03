"""The day gate of the sleep-on-facts and block-quest workflows (cloud/common/daygate.py)."""

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "daygate.py"
spec = importlib.util.spec_from_file_location("daygate", GATE)
daygate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(daygate)


def at(hour, day=2):
    return datetime(2026, 12, day, hour, 30, tzinfo=timezone.utc)


def test_hold_before_the_hour_and_after_todays_row():
    video = {"date": "2026-12-02", "video_id": "abc"}                      # sleep rows carry no kind
    marathon = {"date": "2026-12-02", "kind": "marathon", "video_id": "m"}
    shorts = {"date": "2026-12-02", "kind": "shorts", "video_id": "s"}
    assert "before 08:00" in daygate.hold([], kind="video", from_hour=8, now=at(3))
    assert daygate.hold([], kind="video", from_hour=8, now=at(8)) is None
    assert "abc" in daygate.hold([video], kind="video", from_hour=8, now=at(15))
    assert daygate.hold([marathon], kind="video", from_hour=8, now=at(15)) is None      # a marathon is not the day's video
    assert daygate.hold([video], kind="video", from_hour=8, now=at(15, day=3)) is None  # yesterday's row
    assert daygate.hold([shorts], kind="shorts", from_hour=10, now=at(12))
    assert daygate.hold([video], kind="shorts", from_hour=10, now=at(12)) is None
    assert daygate.hold([video], kind="video", from_hour=8, now=at(3), scheduled=False) is None   # manual runs go on
    assert daygate.load_rows("/nonexistent/ledger.json") == []


def test_hold_by_age_for_a_pipeline_whose_triggers_start_a_day_late():
    short = {"date": "2026-12-02", "at": "2026-12-02T16:54:56Z", "kind": "short", "video_id": "s"}
    long_ = {"date": "2026-12-01", "at": "2026-12-01T03:48:08Z", "kind": "long", "video_id": "l"}
    rows = [long_, short]
    assert "under 20 h" in daygate.hold(rows, kind="short", from_hour=0, now=at(3, day=3), min_age_hours=20)   # 10.6 h
    assert daygate.hold(rows, kind="short", from_hour=0, now=at(13, day=3), min_age_hours=20) is None        # 20.6 h
    assert "under 38 h" in daygate.hold(rows, kind="long", from_hour=0, now=at(13, day=2), min_age_hours=38)  # 33.7 h
    assert daygate.hold(rows, kind="long", from_hour=0, now=at(19, day=2), min_age_hours=38) is None         # 39.7 h
    assert daygate.hold([], kind="short", from_hour=0, now=at(3), min_age_hours=20) is None                  # none yet
    assert daygate.hold(rows, kind="short", from_hour=0, now=at(3, day=3), min_age_hours=20, scheduled=False) is None
    assert daygate.hold([{"date": "2026-12-02", "kind": "short"}], kind="short", from_hour=0, now=at(13, day=2),
                        min_age_hours=20)                                  # no time on the row: noon of its date


def run_gate(tmp_path, event, rows):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps(rows), encoding="utf-8")
    out = tmp_path / "out.txt"
    env = dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_OUTPUT=str(out))
    subprocess.run([sys.executable, "-I", "-S", str(GATE), "--ledger", str(ledger), "--kind", "video", "--from-hour", "0"],
                   env=env, check=True, capture_output=True)               # -S: no site-packages
    return out.read_text().strip()


def test_gate_script_runs_without_dependencies(tmp_path):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert run_gate(tmp_path, "workflow_dispatch", [{"date": today, "video_id": "x"}]) == "go=true"
    assert run_gate(tmp_path, "schedule", [{"date": today, "video_id": "x"}]).endswith("go=false")
    assert run_gate(tmp_path, "schedule", [{"date": "2020-01-01", "video_id": "x"}]).endswith("go=true")
    ledger, out = tmp_path / "dx.json", tmp_path / "dx.txt"
    now = datetime.now(timezone.utc).replace(microsecond=0)
    ledger.write_text(json.dumps([{"date": str(now.date()), "at": now.isoformat(), "kind": "short"}]), encoding="utf-8")
    for event, want in (("schedule", "go=false"), ("workflow_dispatch", "go=true")):
        out.write_text("")
        r = subprocess.run([sys.executable, "-I", "-S", str(GATE), "--ledger", str(ledger), "--kind", "short",
                            "--min-age-hours", "20"], env=dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_OUTPUT=str(out)),
                           check=True, capture_output=True, text=True)
        assert out.read_text().strip() == want, r.stdout
