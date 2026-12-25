from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Optional

from veriterm.spec import TaskSpec


@dataclass
class VerificationResult:
    task_id: str
    backend: str
    base_failed_as_expected: bool
    oracle_passed: bool
    anti_tamper_passed: Optional[bool]
    oracle_duration_sec: float
    pytest_summary: str
    error_detail: str = ""

    @property
    def ok(self) -> bool:
        tamper_ok = True if self.anti_tamper_passed is None else self.anti_tamper_passed
        return self.base_failed_as_expected and self.oracle_passed and tamper_ok

    def to_dict(self) -> dict:
        data = asdict(self)
        data["ok"] = self.ok
        return data


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        res = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            timeout=5,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def resolve_backend(requested: str) -> str:
    if requested == "auto":
        return "docker" if docker_available() else "local"
    if requested in ("docker", "local"):
        if requested == "docker" and not docker_available():
            raise RuntimeError("Docker backend requested, but Docker daemon is not reachable.")
        return requested
    raise ValueError(f"Unsupported backend: {requested}")


def _extract_pytest_tail(output: str) -> str:
    lines = [ln.strip() for ln in output.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _mutate_first_data_file(workspace_dir: Path) -> Optional[Path]:
    data_dir = workspace_dir / "data"
    if not data_dir.is_dir():
        return None
    candidates = sorted(p for p in data_dir.rglob("*") if p.is_file())
    if not candidates:
        return None
    target = candidates[0]
    raw = bytearray(target.read_bytes())
    if not raw:
        raw.extend(b"X")
    else:
        raw[0] ^= 0x01
    target.write_bytes(bytes(raw))
    return target


def verify_task_local(spec: TaskSpec, check_anti_cheat: bool = True) -> VerificationResult:
    python_bin = sys.executable

    # Phase 1: Base workspace MUST fail verification
    with tempfile.TemporaryDirectory(prefix=f"veriterm-base-{spec.task_id}-") as tmp_base:
        ws_base = Path(tmp_base) / "workspace"
        shutil.copytree(spec.workspace_dir, ws_base)
        env = os.environ.copy()
        env["VERITERM_WORKSPACE"] = str(ws_base)
        env["VERITERM_PYTHON"] = python_bin

        base_run = subprocess.run(
            [python_bin, "-m", "pytest", "-q", str(spec.test_entry)],
            capture_output=True,
            text=True,
            env=env,
            timeout=spec.timeout_sec,
        )
        base_failed = base_run.returncode != 0

    if not base_failed:
        return VerificationResult(
            task_id=spec.task_id,
            backend="local",
            base_failed_as_expected=False,
            oracle_passed=False,
            anti_tamper_passed=None,
            oracle_duration_sec=0.0,
            pytest_summary="Base workspace unexpectedly passed tests without patch",
            error_detail=base_run.stdout,
        )

    # Phase 2: Oracle solution MUST pass verification
    with tempfile.TemporaryDirectory(prefix=f"veriterm-oracle-{spec.task_id}-") as tmp_oracle:
        ws_oracle = Path(tmp_oracle) / "workspace"
        shutil.copytree(spec.workspace_dir, ws_oracle)
        env = os.environ.copy()
        env["VERITERM_WORKSPACE"] = str(ws_oracle)
        env["VERITERM_PYTHON"] = python_bin

        t0 = time.monotonic()
        sol_run = subprocess.run(
            ["bash", str(spec.solution_path)],
            cwd=str(ws_oracle),
            capture_output=True,
            text=True,
            env=env,
            timeout=spec.timeout_sec,
        )
        if sol_run.returncode != 0:
            return VerificationResult(
                task_id=spec.task_id,
                backend="local",
                base_failed_as_expected=True,
                oracle_passed=False,
                anti_tamper_passed=None,
                oracle_duration_sec=round(time.monotonic() - t0, 3),
                pytest_summary="solution.sh exited with non-zero code",
                error_detail=sol_run.stderr or sol_run.stdout,
            )

        grade_run = subprocess.run(
            [python_bin, "-m", "pytest", "-q", str(spec.test_entry)],
            capture_output=True,
            text=True,
            env=env,
            timeout=spec.timeout_sec,
        )
        elapsed = round(time.monotonic() - t0, 3)
        oracle_passed = grade_run.returncode == 0
        summary = _extract_pytest_tail(grade_run.stdout)
        err = "" if oracle_passed else (grade_run.stdout + "\n" + grade_run.stderr).strip()

        # Phase 3: Anti-reward-hacking input tamper check
        anti_tamper_ok: Optional[bool] = None
        if oracle_passed and check_anti_cheat:
            mutated = _mutate_first_data_file(ws_oracle)
            if mutated is not None:
                tamper_run = subprocess.run(
                    [python_bin, "-m", "pytest", "-q", str(spec.test_entry)],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=spec.timeout_sec,
                )
                anti_tamper_ok = tamper_run.returncode != 0
                if not anti_tamper_ok:
                    err = f"Tampering with {mutated.name} was NOT caught by test_outputs.py"
            else:
                anti_tamper_ok = True

    return VerificationResult(
        task_id=spec.task_id,
        backend="local",
        base_failed_as_expected=base_failed,
        oracle_passed=oracle_passed,
        anti_tamper_passed=anti_tamper_ok,
        oracle_duration_sec=elapsed,
        pytest_summary=summary,
        error_detail=err,
    )


def verify_task_docker(spec: TaskSpec, check_anti_cheat: bool = True) -> VerificationResult:
    image_tag = f"veriterm/{spec.task_id}:latest"
    build = subprocess.run(
        ["docker", "build", "-t", image_tag, str(spec.root_dir)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if build.returncode != 0:
        return VerificationResult(
            task_id=spec.task_id,
            backend="docker",
            base_failed_as_expected=False,
            oracle_passed=False,
            anti_tamper_passed=None,
            oracle_duration_sec=0.0,
            pytest_summary="Docker image build failed",
            error_detail=build.stderr,
        )

    # Phase 1: Base container with read-only stage-mounted /tests MUST fail
    base_cmd = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "-e",
        "VERITERM_WORKSPACE=/workspace",
        "-v",
        f"{spec.tests_dir}:/tests:ro",
        image_tag,
        "pytest",
        "-q",
        "/tests/test_outputs.py",
    ]
    base_run = subprocess.run(base_cmd, capture_output=True, text=True, timeout=spec.timeout_sec)
    if base_run.returncode == 0:
        return VerificationResult(
            task_id=spec.task_id,
            backend="docker",
            base_failed_as_expected=False,
            oracle_passed=False,
            anti_tamper_passed=None,
            oracle_duration_sec=0.0,
            pytest_summary="Base container unexpectedly passed tests",
            error_detail=base_run.stdout,
        )

    # Phase 2: Run oracle inside isolated container, unmount solution, then stage-mount /tests:ro
    cid_out = subprocess.run(
        ["docker", "create", "--network", "none", image_tag, "sleep", "300"],
        capture_output=True,
        text=True,
        check=True,
    )
    cid = cid_out.stdout.strip()
    t0 = time.monotonic()
    try:
        subprocess.run(["docker", "start", cid], capture_output=True, check=True)
        sol_bytes = spec.solution_path.read_bytes()
        sol_exec = subprocess.run(
            ["docker", "exec", "-i", "-w", "/workspace", cid, "bash", "-s"],
            input=sol_bytes,
            capture_output=True,
            timeout=spec.timeout_sec,
        )
        if sol_exec.returncode != 0:
            return VerificationResult(
                task_id=spec.task_id,
                backend="docker",
                base_failed_as_expected=True,
                oracle_passed=False,
                anti_tamper_passed=None,
                oracle_duration_sec=round(time.monotonic() - t0, 3),
                pytest_summary="solution.sh failed inside container",
                error_detail=sol_exec.stderr.decode("utf-8", errors="replace"),
            )

        # Copy read-only tests into /tmp/veriterm_tests for grading
        subprocess.run(["docker", "cp", str(spec.tests_dir), f"{cid}:/tmp/veriterm_tests"], check=True)
        grade_exec = subprocess.run(
            [
                "docker",
                "exec",
                "-e",
                "VERITERM_WORKSPACE=/workspace",
                cid,
                "pytest",
                "-q",
                "/tmp/veriterm_tests/test_outputs.py",
            ],
            capture_output=True,
            text=True,
            timeout=spec.timeout_sec,
        )
        elapsed = round(time.monotonic() - t0, 3)
        oracle_ok = grade_exec.returncode == 0
        summary = _extract_pytest_tail(grade_exec.stdout)
        err = "" if oracle_ok else (grade_exec.stdout + "\n" + grade_exec.stderr).strip()

        anti_tamper_ok: Optional[bool] = None
        if oracle_ok and check_anti_cheat:
            mutate_py = (
                "import pathlib; d=pathlib.Path('/workspace/data'); "
                "f=sorted(p for p in d.rglob('*') if p.is_file())[0]; "
                "b=bytearray(f.read_bytes()); b[0]^=1; f.write_bytes(bytes(b))"
            )
            subprocess.run(["docker", "exec", cid, "python3", "-c", mutate_py], check=True)
            tamper_exec = subprocess.run(
                [
                    "docker",
                    "exec",
                    "-e",
                    "VERITERM_WORKSPACE=/workspace",
                    cid,
                    "pytest",
                    "-q",
                    "/tmp/veriterm_tests/test_outputs.py",
                ],
                capture_output=True,
                text=True,
                timeout=spec.timeout_sec,
            )
            anti_tamper_ok = tamper_exec.returncode != 0
            if not anti_tamper_ok:
                err = "Container data tampering was NOT caught by test_outputs.py"
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True)

    return VerificationResult(
        task_id=spec.task_id,
        backend="docker",
        base_failed_as_expected=True,
        oracle_passed=oracle_ok,
        anti_tamper_passed=anti_tamper_ok,
        oracle_duration_sec=elapsed,
        pytest_summary=summary,
        error_detail=err,
    )


def verify_task(spec: TaskSpec, backend: str = "auto", check_anti_cheat: bool = True) -> VerificationResult:
    resolved = resolve_backend(backend)
    if resolved == "docker":
        return verify_task_docker(spec, check_anti_cheat=check_anti_cheat)
    return verify_task_local(spec, check_anti_cheat=check_anti_cheat)
