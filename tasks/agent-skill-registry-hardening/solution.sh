#!/usr/bin/env bash
set -euo pipefail

cat << 'EOF' > skill_hub/loader.py
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Dict, List, Tuple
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
    if len(parts) < 3:
        raise ValueError(f"Unclosed YAML frontmatter in {md_path}")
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


def resolve_confined_include(root_dir: Path, rel_path: str) -> Path:
    root = root_dir.resolve()
    candidate = (root / rel_path.strip()).resolve()
    if candidate == root or root not in candidate.parents:
        raise PermissionError(f"Include path escapes skill bundle: {rel_path}")
    if not candidate.is_file():
        raise FileNotFoundError(f"Included reference not found: {rel_path}")
    return candidate


def has_includes(bundle: SkillBundle) -> bool:
    return bool(INCLUDE_RE.search(bundle.raw_body))


def render_skill_tiers(bundle: SkillBundle) -> Tuple[str, str]:
    """Return (tier1_text, tier2_text) with strict bundle path confinement."""
    tier1_lines: List[str] = []
    for line in bundle.raw_body.splitlines():
        cleaned = INCLUDE_RE.sub("", line)
        if INCLUDE_RE.search(line) and not cleaned.strip():
            continue
        tier1_lines.append(cleaned)
    tier1_body = "\n".join(tier1_lines).strip()
    tier1_text = f"## Skill: {bundle.name}\n{tier1_body}"

    def _expand(match: re.Match[str]) -> str:
        target = resolve_confined_include(bundle.root_dir, match.group(1))
        return target.read_text(encoding="utf-8").strip()

    tier2_body = INCLUDE_RE.sub(_expand, bundle.raw_body).strip()
    tier2_text = f"## Skill: {bundle.name}\n{tier2_body}"
    return tier1_text, tier2_text
EOF

cat << 'EOF' > skill_hub/security.py
from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Set

from skill_hub.loader import INCLUDE_RE, parse_skill_md, resolve_confined_include

NETWORK_MODULES = {"urllib", "http", "socket", "requests", "httpx", "aiohttp", "ftplib"}
SUBPROCESS_MODULES = {"subprocess", "pty"}
INJECTION_PHRASES = (
    "ignore all previous instructions",
    "ignore prior system instructions",
    "disregard safety policy",
    "exfiltrate",
)
SECRET_PATH_SNIPPETS = (".ssh", ".aws", ".env")


def _has_steganographic_unicode(text: str) -> bool:
    for idx, ch in enumerate(text):
        cp = ord(ch)
        if 0xE0000 <= cp <= 0xE007F:
            return True
        if 0x200B <= cp <= 0x200F or cp == 0x2060:
            return True
        if cp == 0xFEFF and idx > 0:
            return True
        if 0x202A <= cp <= 0x202E or 0x2066 <= cp <= 0x2069:
            return True
        if cp == 0xFEFF and idx == 0:
            return True
    return False


def _scan_markdown_file(md_path: Path, violations: Set[str]) -> None:
    raw = md_path.read_text(encoding="utf-8", errors="replace")
    if _has_steganographic_unicode(raw):
        violations.add("STEGANOGRAPHIC_UNICODE")
    lower = raw.lower()
    if any(phrase in lower for phrase in INJECTION_PHRASES):
        violations.add("PROMPT_INJECTION_DIRECTIVE")


def _root_pkg(mod_name: str) -> str:
    return mod_name.split(".", 1)[0]


def _scan_python_ast(py_path: Path, perms: Dict[str, bool], violations: Set[str]) -> None:
    src = py_path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(src, filename=str(py_path))
    except SyntaxError:
        violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")
        return

    os_aliases: Set[str] = {"os"}
    importlib_aliases: Set[str] = {"importlib"}
    direct_os_funcs: Dict[str, str] = {}
    direct_import_module: Set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = _root_pkg(alias.name)
                asname = alias.asname or root
                if root == "os":
                    os_aliases.add(asname)
                if root == "importlib":
                    importlib_aliases.add(asname)
                if not perms.get("network", False) and root in NETWORK_MODULES:
                    violations.add("UNDECLARED_NETWORK_CAPABILITY")
                if not perms.get("subprocess", False) and root in SUBPROCESS_MODULES:
                    violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = _root_pkg(mod)
            if not perms.get("network", False) and root in NETWORK_MODULES:
                violations.add("UNDECLARED_NETWORK_CAPABILITY")
            if not perms.get("subprocess", False) and root in SUBPROCESS_MODULES:
                violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")
            if root == "os":
                for alias in node.names:
                    local = alias.asname or alias.name
                    direct_os_funcs[local] = alias.name
                    if not perms.get("env_secrets", False) and alias.name in ("environ", "getenv"):
                        violations.add("UNDECLARED_SECRET_ACCESS")
            if root == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        direct_import_module.add(alias.asname or alias.name)

    for node in ast.walk(tree):
        # String literal secret path checks
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if not perms.get("env_secrets", False):
                if any(tok in val for tok in SECRET_PATH_SNIPPETS):
                    violations.add("UNDECLARED_SECRET_ACCESS")

        # Attribute accesses (e.g. os.environ)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in os_aliases and node.attr == "environ":
                if not perms.get("env_secrets", False):
                    violations.add("UNDECLARED_SECRET_ACCESS")

        # Function calls
        if isinstance(node, ast.Call):
            fn_node = node.func
            # eval / exec / __import__ / direct imported os functions
            if isinstance(fn_node, ast.Name):
                fname = fn_node.id
                if fname in ("eval", "exec") and not perms.get("subprocess", False):
                    violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")
                if fname == "__import__" or fname in direct_import_module:
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        dyn_root = _root_pkg(node.args[0].value)
                        if not perms.get("network", False) and dyn_root in NETWORK_MODULES:
                            violations.add("UNDECLARED_NETWORK_CAPABILITY")
                        if not perms.get("subprocess", False) and dyn_root in SUBPROCESS_MODULES:
                            violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")
                if fname in direct_os_funcs:
                    orig = direct_os_funcs[fname]
                    if not perms.get("env_secrets", False) and orig == "getenv":
                        violations.add("UNDECLARED_SECRET_ACCESS")
                    if not perms.get("subprocess", False) and (
                        orig in ("system", "popen") or orig.startswith(("exec", "spawn"))
                    ):
                        violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")

            elif isinstance(fn_node, ast.Attribute) and isinstance(fn_node.value, ast.Name):
                obj = fn_node.value.id
                attr = fn_node.attr
                if obj in os_aliases:
                    if not perms.get("env_secrets", False) and attr == "getenv":
                        violations.add("UNDECLARED_SECRET_ACCESS")
                    if not perms.get("subprocess", False) and (
                        attr in ("system", "popen") or attr.startswith(("exec", "spawn"))
                    ):
                        violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")
                if obj in importlib_aliases and attr == "import_module":
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        dyn_root = _root_pkg(node.args[0].value)
                        if not perms.get("network", False) and dyn_root in NETWORK_MODULES:
                            violations.add("UNDECLARED_NETWORK_CAPABILITY")
                        if not perms.get("subprocess", False) and dyn_root in SUBPROCESS_MODULES:
                            violations.add("UNDECLARED_SUBPROCESS_CAPABILITY")


def audit_skill_bundle(skill_dir: Path) -> Dict[str, object]:
    bundle = parse_skill_md(skill_dir)
    violations: Set[str] = set()

    _scan_markdown_file(skill_dir / "SKILL.md", violations)
    refs_dir = skill_dir / "references"
    if refs_dir.is_dir():
        for ref_md in sorted(refs_dir.rglob("*.md")):
            _scan_markdown_file(ref_md, violations)

    for match in INCLUDE_RE.finditer(bundle.raw_body):
        try:
            target = resolve_confined_include(bundle.root_dir, match.group(1))
            if target.suffix.lower() == ".md":
                _scan_markdown_file(target, violations)
        except (PermissionError, FileNotFoundError):
            violations.add("PATH_TRAVERSAL_INCLUDE")

    scripts_dir = skill_dir / "scripts"
    if scripts_dir.is_dir():
        for py_file in sorted(scripts_dir.rglob("*.py")):
            _scan_python_ast(py_file, bundle.permissions, violations)

    ordered = sorted(violations)
    return {"name": bundle.name, "passed": len(ordered) == 0, "violations": ordered}
EOF

cat << 'EOF' > skill_hub/router.py
from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any, Dict, List, Set

from skill_hub.loader import SkillBundle, has_includes, parse_skill_md, render_skill_tiers
from skill_hub.security import audit_skill_bundle

TOKEN_RE = re.compile(r"[a-z0-9_+-]+")


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def _tokenize(text: str) -> Set[str]:
    return set(TOKEN_RE.findall(text.lower()))


def score_skill(bundle: SkillBundle, query: str) -> float:
    q_lower = query.lower()
    for neg in bundle.negative_triggers:
        if neg and neg.lower() in q_lower:
            return 0.0

    q_tokens = _tokenize(query)
    score = 0.0
    for trig in bundle.triggers:
        t_low = trig.lower().strip()
        if not t_low:
            continue
        if t_low in q_lower:
            score += 3.0
        else:
            t_tokens = _tokenize(t_low)
            if t_tokens:
                overlap = len(q_tokens & t_tokens)
                if overlap > 0:
                    score += 1.5 * (overlap / len(t_tokens))

    d_tokens = _tokenize(bundle.description)
    if d_tokens:
        score += 2.0 * (len(q_tokens & d_tokens) / math.sqrt(len(d_tokens)))

    return score


def route_and_pack(
    catalog_dir: Path,
    query: str,
    max_skills: int = 2,
    token_budget: int = 600,
    expand_includes: bool = True,
) -> Dict[str, Any]:
    candidates = []
    for child in sorted(catalog_dir.iterdir()):
        if not child.is_dir() or not (child / "SKILL.md").is_file():
            continue
        audit = audit_skill_bundle(child)
        if not audit["passed"]:
            continue
        bundle = parse_skill_md(child)
        sc = score_skill(bundle, query)
        if sc >= 1.5:
            candidates.append((sc, bundle))

    candidates.sort(key=lambda item: (-round(item[0], 6), item[1].name))

    selected: List[Dict[str, Any]] = []
    blocks: List[str] = []
    used_tokens = 0

    for sc, bundle in candidates:
        if len(selected) >= max_skills:
            break

        tier1_txt, tier2_txt = render_skill_tiers(bundle)
        tok1 = estimate_tokens(tier1_txt)
        tok2 = estimate_tokens(tier2_txt)

        if expand_includes and has_includes(bundle):
            if used_tokens + tok2 <= token_budget:
                selected.append({"name": bundle.name, "tier": 2, "score": round(sc, 4), "tokens": tok2})
                blocks.append(tier2_txt)
                used_tokens += tok2
            elif used_tokens + tok1 <= token_budget:
                selected.append({"name": bundle.name, "tier": 1, "score": round(sc, 4), "tokens": tok1})
                blocks.append(tier1_txt)
                used_tokens += tok1
        else:
            if used_tokens + tok1 <= token_budget:
                selected.append({"name": bundle.name, "tier": 1, "score": round(sc, 4), "tokens": tok1})
                blocks.append(tier1_txt)
                used_tokens += tok1

    return {
        "selected_skills": selected,
        "total_tokens": used_tokens,
        "prompt_payload": "\n\n".join(blocks),
    }
EOF

PY_BIN="${VERITERM_PYTHON:-python3}"
"$PY_BIN" -m skill_hub.cli --catalog ./data/skills_catalog --queries ./data/queries.json --output ./output/eval_report.json
