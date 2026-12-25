from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List
import yaml

REQUIRED_MANIFEST_KEYS = {"id", "domain", "difficulty", "language", "timeout_sec", "tags", "summary"}
FORBIDDEN_WORKSPACE_NAMES = {"solution.sh", "test_outputs.py"}


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    domain: str
    difficulty: str
    language: str
    timeout_sec: int
    tags: List[str]
    summary: str
    root_dir: Path

    @property
    def instruction_path(self) -> Path:
        return self.root_dir / "instruction.md"

    @property
    def dockerfile_path(self) -> Path:
        return self.root_dir / "Dockerfile"

    @property
    def dockerignore_path(self) -> Path:
        return self.root_dir / ".dockerignore"

    @property
    def workspace_dir(self) -> Path:
        return self.root_dir / "workspace"

    @property
    def solution_path(self) -> Path:
        return self.root_dir / "solution.sh"

    @property
    def tests_dir(self) -> Path:
        return self.root_dir / "tests"

    @property
    def test_entry(self) -> Path:
        return self.tests_dir / "test_outputs.py"


def load_task(task_dir: Path) -> TaskSpec:
    manifest_path = task_dir / "task.yaml"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing task.yaml in {task_dir}")

    raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid YAML mapping in {manifest_path}")

    missing = REQUIRED_MANIFEST_KEYS - set(raw.keys())
    if missing:
        raise ValueError(f"{manifest_path} missing required keys: {sorted(missing)}")

    if raw["id"] != task_dir.name:
        raise ValueError(f"Task id '{raw['id']}' does not match directory '{task_dir.name}'")

    return TaskSpec(
        task_id=str(raw["id"]),
        domain=str(raw["domain"]),
        difficulty=str(raw["difficulty"]),
        language=str(raw["language"]),
        timeout_sec=int(raw["timeout_sec"]),
        tags=[str(t) for t in raw["tags"]],
        summary=str(raw["summary"]).strip(),
        root_dir=task_dir.resolve(),
    )


def discover_tasks(repo_root: Path) -> List[TaskSpec]:
    tasks_root = repo_root / "tasks"
    if not tasks_root.is_dir():
        return []
    specs = []
    for child in sorted(tasks_root.iterdir()):
        if child.is_dir() and (child / "task.yaml").is_file():
            specs.append(load_task(child))
    return specs


def audit_task_isolation(spec: TaskSpec) -> List[str]:
    """Static audit checking file completeness and ensuring zero answer/test leakage in workspace."""
    issues: List[str] = []
    for required in (
        spec.instruction_path,
        spec.dockerfile_path,
        spec.dockerignore_path,
        spec.solution_path,
        spec.test_entry,
    ):
        if not required.is_file():
            issues.append(f"Missing required file: {required.relative_to(spec.root_dir)}")

    if not spec.workspace_dir.is_dir():
        issues.append("Missing workspace/ directory")
        return issues

    # Verify workspace never contains oracle solution, grading scripts, or pre-populated output artifacts
    for p in spec.workspace_dir.rglob("*"):
        if p.name in FORBIDDEN_WORKSPACE_NAMES:
            issues.append(f"Leaked grading/oracle file inside workspace: {p.relative_to(spec.root_dir)}")
    if (spec.workspace_dir / "output").exists():
        issues.append("workspace/output should not be pre-populated before execution")

    # Verify Dockerfile only copies workspace/ and never copies tests/ or solution.sh
    if spec.dockerfile_path.is_file():
        df_text = spec.dockerfile_path.read_text(encoding="utf-8")
        for line in df_text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("COPY", "ADD")):
                if "tests" in stripped or "solution.sh" in stripped:
                    issues.append(f"Dockerfile leaks grading/solution asset: '{stripped}'")

    if spec.dockerignore_path.is_file():
        di_lines = {ln.strip() for ln in spec.dockerignore_path.read_text(encoding="utf-8").splitlines()}
        if "tests" not in di_lines or "solution.sh" not in di_lines:
            issues.append(".dockerignore must exclude both 'tests' and 'solution.sh' from build context")

    return issues
