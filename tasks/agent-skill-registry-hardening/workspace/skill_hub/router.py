from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any, Dict, List

from skill_hub.loader import parse_skill_md, render_skill_text
from skill_hub.security import audit_skill_bundle


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def route_and_pack(
    catalog_dir: Path,
    query: str,
    max_skills: int = 2,
    token_budget: int = 600,
    expand_includes: bool = True,
) -> Dict[str, Any]:
    """Buggy router: unnormalized word overlap, ignores negative_triggers and token_budget."""
    q_words = set(re.findall(r"[a-z0-9_+-]+", query.lower()))
    scored = []
    for child in sorted(catalog_dir.iterdir()):
        if not child.is_dir() or not (child / "SKILL.md").is_file():
            continue
        audit = audit_skill_bundle(child)
        if not audit["passed"]:
            continue
        bundle = parse_skill_md(child)
        # Buggy: counts raw word matches across full raw_body + description (verbose skills hijack!)
        blob_words = re.findall(r"[a-z0-9_+-]+", (bundle.description + " " + bundle.raw_body).lower())
        raw_hits = sum(1 for w in blob_words if w in q_words)
        if raw_hits > 0:
            scored.append((float(raw_hits), bundle))

    scored.sort(key=lambda x: (-x[0], x[1].name))
    selected = []
    blocks = []
    total_tok = 0
    for sc, bundle in scored[:max_skills]:
        txt = render_skill_text(bundle, expand_includes=expand_includes)
        tok = estimate_tokens(txt)
        selected.append({"name": bundle.name, "tier": 2 if expand_includes else 1, "score": round(sc, 4), "tokens": tok})
        blocks.append(txt)
        total_tok += tok

    return {
        "selected_skills": selected,
        "total_tokens": total_tok,
        "prompt_payload": "\n\n".join(blocks),
    }
