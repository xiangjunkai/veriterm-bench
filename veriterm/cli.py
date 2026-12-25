from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import List, Optional

from veriterm.sandbox import verify_task
from veriterm.spec import TaskSpec, audit_task_isolation, discover_tasks


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _select_tasks(all_specs: List[TaskSpec], task_id: Optional[str]) -> List[TaskSpec]:
    if not task_id:
        return all_specs
    matched = [s for s in all_specs if s.task_id == task_id]
    if not matched:
        available = ", ".join(s.task_id for s in all_specs)
        raise SystemExit(f"Unknown task '{task_id}'. Available: {available}")
    return matched


def cmd_list(args: argparse.Namespace) -> int:
    specs = discover_tasks(args.root)
    print(f"{'TASK ID':<34} {'DOMAIN':<26} {'LANG':<8} {'DIFFICULTY':<12}")
    print("-" * 84)
    for s in specs:
        print(f"{s.task_id:<34} {s.domain:<26} {s.language:<8} {s.difficulty:<12}")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    specs = _select_tasks(discover_tasks(args.root), args.task)
    failed = 0
    for s in specs:
        issues = audit_task_isolation(s)
        if issues:
            failed += 1
            print(f"[FAIL] {s.task_id}")
            for issue in issues:
                print(f"       - {issue}")
        else:
            print(f"[PASS] {s.task_id}: structure and workspace isolation clean")
    return 1 if failed else 0


def cmd_verify(args: argparse.Namespace) -> int:
    specs = _select_tasks(discover_tasks(args.root), args.task)
    results = []
    any_failed = False

    for s in specs:
        issues = audit_task_isolation(s)
        if issues:
            any_failed = True
            print(f"[AUDIT-FAIL] {s.task_id}: {'; '.join(issues)}")
            continue

        res = verify_task(s, backend=args.backend, check_anti_cheat=args.check_anti_cheat)
        results.append(res.to_dict())
        status = "PASS" if res.ok else "FAIL"
        if not res.ok:
            any_failed = True
        tamper_label = (
            "n/a"
            if res.anti_tamper_passed is None
            else ("caught" if res.anti_tamper_passed else "MISSED")
        )
        print(
            f"[{status}] {res.task_id:<32} backend={res.backend:<6} "
            f"base_fail={res.base_failed_as_expected} oracle_pass={res.oracle_passed} "
            f"tamper_guard={tamper_label} ({res.oracle_duration_sec:.2f}s) | {res.pytest_summary}"
        )
        if res.error_detail:
            print(res.error_detail)

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    return 1 if any_failed else 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="veriterm", description="VeriTerm benchmark verification CLI.")
    parser.add_argument("--root", type=Path, default=_repo_root(), help="Benchmark repository root.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available benchmark tasks.")

    p_audit = sub.add_parser("audit", help="Static audit of task structure and grading isolation.")
    p_audit.add_argument("--task", type=str, default=None)

    p_verify = sub.add_parser("verify", help="Run Base-Fail, Oracle-Pass, and Anti-Tamper checks.")
    p_verify.add_argument("--task", type=str, default=None)
    p_verify.add_argument("--backend", choices=["auto", "docker", "local"], default="auto")
    p_verify.add_argument("--check-anti-cheat", action="store_true", default=True)
    p_verify.add_argument("--no-anti-cheat", dest="check_anti_cheat", action="store_false")
    p_verify.add_argument("--json-out", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "audit":
        return cmd_audit(args)
    if args.command == "verify":
        return cmd_verify(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
