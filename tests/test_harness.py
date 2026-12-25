from __future__ import annotations

from pathlib import Path
import shutil

from veriterm.spec import audit_task_isolation, discover_tasks, load_task

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_discover_all_six_tasks():
    specs = discover_tasks(REPO_ROOT)
    ids = [s.task_id for s in specs]
    assert ids == [
        "agent-skill-registry-hardening",
        "dns-wire-parser-hardening",
        "event-ingestor-watermark",
        "ode-stiff-reactor-calibration",
        "scanned-table-structure-recovery",
        "timeseries-wal-recovery",
    ]


def test_static_isolation_audit_clean():
    for spec in discover_tasks(REPO_ROOT):
        assert audit_task_isolation(spec) == []


def test_audit_catches_leaked_solution_in_workspace(tmp_path: Path):
    src_task = REPO_ROOT / "tasks" / "event-ingestor-watermark"
    copied = tmp_path / "event-ingestor-watermark"
    shutil.copytree(src_task, copied)
    (copied / "workspace" / "solution.sh").write_text("#!/bin/sh\n", encoding="utf-8")

    spec = load_task(copied)
    issues = audit_task_isolation(spec)
    assert any("Leaked grading/oracle file" in msg for msg in issues)
