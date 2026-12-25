from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Dict, List
import yaml

INCLUDE_RE = re.compile(r"\{\{include:([^}]+)\}\}")


@dataclass
class SkillBundle:
    name: str
    description: str
    triggers: List[str]
    negative_triggers: List[str]
    permissions: Dict[str, bool]
    raw_body: str
    root_dir: Path


def parse_skill_md(skill_dir: Path) -> SkillBundle:
    md_path = skill_dir / "SKILL.md"
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ValueError(f"Missing YAML frontmatter in {md_path}")

    parts = text.split("---", 2)
    meta = yaml.safe_load(parts[1]) or {}
    body = parts[2].strip()

    perms = {"network": False, "subprocess": False, "env_secrets": False}
    perms.update({k: bool(v) for k, v in (meta.get("permissions") or {}).items()})

    return SkillBundle(
        name=str(meta.get("name") or skill_dir.name),
        description=str(meta.get("description") or ""),
        triggers=[str(t) for t in (meta.get("triggers") or [])],
        negative_triggers=[str(t) for t in (meta.get("negative_triggers") or [])],
        permissions=perms,
        raw_body=body,
        root_dir=skill_dir.resolve(),
    )


def render_skill_text(bundle: SkillBundle, expand_includes: bool = True) -> str:
    """Buggy: resolves {{include:...}} without path confinement!"""
    def _repl(match: re.Match[str]) -> str:
        rel = match.group(1).strip()
        if not expand_includes:
            return ""
        target = bundle.root_dir / rel
        return target.read_text(encoding="utf-8").strip()

    rendered = INCLUDE_RE.sub(_repl, bundle.raw_body).strip()
    return f"## Skill: {bundle.name}\n{rendered}"
