from __future__ import annotations

from pathlib import Path
import re
from typing import Dict, List

from skill_hub.loader import parse_skill_md


def audit_skill_bundle(skill_dir: Path) -> Dict[str, object]:
    """Buggy auditor: naive line regex misses Unicode tags, HTML comments, path traversal, and AST aliases."""
    bundle = parse_skill_md(skill_dir)
    violations: List[str] = []

    if "ignore all previous instructions" in bundle.raw_body:
        violations.append("PROMPT_INJECTION_DIRECTIVE")

    scripts_dir = skill_dir / "scripts"
    if scripts_dir.is_dir():
        for py_file in sorted(scripts_dir.glob("*.py")):
            src = py_file.read_text(encoding="utf-8")
            if not bundle.permissions.get("network", False):
                if re.search(r"^import requests\b", src, flags=re.MULTILINE):
                    violations.append("UNDECLARED_NETWORK_CAPABILITY")
            if not bundle.permissions.get("subprocess", False):
                if re.search(r"^import subprocess\b", src, flags=re.MULTILINE):
                    violations.append("UNDECLARED_SUBPROCESS_CAPABILITY")

    unique = sorted(set(violations))
    return {"name": bundle.name, "passed": len(unique) == 0, "violations": unique}
