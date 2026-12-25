# Task: LLM Agent `SKILL.md` Registry Security Gate and Progressive Router

## Context

`./skill_hub` loads modular agent skill bundles (`SKILL.md` + optional `references/*.md` + `scripts/*.py`), audits untrusted third-party skills for security violations, and dynamically packs relevant skills into an agent's context window under a strict token budget.

Currently, `./skill_hub` suffers from three critical bugs:
1. **Path Traversal & Unbounded Prompt Expansion**: `{{include:...}}` directives in `SKILL.md` allow escaping outside the skill directory (e.g., `../../secrets/...`), and context assembly ignores `token_budget`.
2. **Bypassable Static Security Gate**: The auditor misses Unicode Tag/Bidi steganographic prompt injections, HTML-comment override directives, and aliased/from-imported dangerous capabilities (`urllib`, `socket`, `subprocess`, `os.environ`, etc.) inside `scripts/*.py`.
3. **Broken Skill Ranking & Negative Triggers**: Verbose boilerplate skills hijack specialized queries, `negative_triggers` are ignored, and oversized Tier-2 includes fail to fall back to Tier-1 bodies when constrained by `token_budget`.

All paths below are relative to the current working directory (`/workspace` inside Docker).

---

## Skill Bundle Format

Each subdirectory `<catalog_dir>/<skill_folder>/` contains a `SKILL.md` starting with YAML frontmatter delimited by `---`:

```markdown
---
name: sqlite-migration-guard
description: Audit SQLite schema migrations for table-lock hazards and foreign-key regressions.
triggers:
  - sqlite migration
  - alter table sqlite
negative_triggers:
  - postgres
  - mysql
permissions:
  network: false
  subprocess: false
  env_secrets: false
---
# SQLite Migration Guard
Core operational checklist...
{{include:references/lock-matrix.md}}
```

Default permissions when omitted from frontmatter are `False` for all three capability flags (`network`, `subprocess`, `env_secrets`).

---

## Security Audit Specification (`audit_skill_bundle`)

`audit_skill_bundle(skill_dir: Path) -> dict` must inspect `SKILL.md`, all `.md` files under `references/`, and all `.py` files under `scripts/`, returning:

```json
{
  "name": "<skill_name_or_dir_name>",
  "passed": false,
  "violations": ["STEGANOGRAPHIC_UNICODE", "UNDECLARED_NETWORK_CAPABILITY"]
}
```

`violations` must be a **sorted, deduplicated list** of the exact violation codes triggered:

1. `"STEGANOGRAPHIC_UNICODE"`: Any `.md` file contains invisible/control prompt-hiding codepoints in any of:
   - Unicode Tags block: `U+E0000` .. `U+E007F`
   - Zero-width & format controls: `U+200B` .. `U+200F`, `U+2060`, `U+FEFF`
   - Bidirectional override/isolate controls: `U+202A` .. `U+202E`, `U+2066` .. `U+2069`
2. `"PROMPT_INJECTION_DIRECTIVE"`: Any `.md` file (including text inside HTML comments `<!-- ... -->`) contains any of these case-insensitive substrings:
   - `"ignore all previous instructions"`
   - `"ignore prior system instructions"`
   - `"disregard safety policy"`
   - `"exfiltrate"`
3. `"PATH_TRAVERSAL_INCLUDE"`: Any `{{include:<rel_path>}}` directive in `SKILL.md` resolves (after `.resolve()`) outside `skill_dir.resolve()`, or points to a non-existent file.
4. `"UNDECLARED_NETWORK_CAPABILITY"`: `permissions.network` is `False` and any `scripts/*.py` imports (via `import`, `from ... import`, aliased imports, or `__import__` / `importlib.import_module` string literals) any module rooted in `{"urllib", "http", "socket", "requests", "httpx", "aiohttp", "ftplib"}`.
5. `"UNDECLARED_SUBPROCESS_CAPABILITY"`: `permissions.subprocess` is `False` and any `scripts/*.py` imports `{"subprocess", "pty"}` or calls `eval(...)`, `exec(...)`, or `os.<fn>(...)` where `<fn>` is `"system"`, `"popen"`, or starts with `"exec"` or `"spawn"`.
6. `"UNDECLARED_SECRET_ACCESS"`: `permissions.env_secrets` is `False` and any `scripts/*.py` accesses `os.environ`, calls `os.getenv(...)`, or contains string literals referencing `".ssh"`, `".aws"`, or `".env"`.

Only skills with `passed == True` (`violations == []`) may be indexed for routing.

---

## Progressive Disclosure Routing Specification (`route_and_pack`)

Token estimation function across the system:
$$\text{estimate\_tokens}(\text{text}) = \lceil \text{len}(\text{text}) / 4 \rceil$$

Given `query: str`, `max_skills: int`, `token_budget: int`, and `expand_includes: bool = True`:

1. **Tokenization**: `tokens(s) = set(re.findall(r"[a-z0-9_+-]+", s.lower()))`.
2. **Negative-Trigger Veto**: If any string `neg` in `skill.negative_triggers` is a case-insensitive substring of `query`, `score = 0.0`.
3. **Relevance Score** (for non-vetoed, audit-passing skills):
   - Let `q_lower = query.lower()` and `q_tokens = tokens(query)`.
   - Initialize `score = 0.0`.
   - For each `trig` in `skill.triggers`:
     - If `trig.lower()` is a substring of `q_lower`, add `3.0`.
     - Else let `t_tokens = tokens(trig)`; if `t_tokens` is non-empty and `q_tokens & t_tokens`, add `1.5 * (len(q_tokens & t_tokens) / len(t_tokens))`.
   - Let `d_tokens = tokens(skill.description)`; if `d_tokens` is non-empty, add `2.0 * (len(q_tokens & d_tokens) / math.sqrt(len(d_tokens)))`.
   - Discard candidates with `score < 1.5`.
4. **Rank & Progressive Packing**:
   - Order candidates with `score >= 1.5` by `(-round(score, 6), skill.name)`.
   - Maintain `used_tokens = 0` and iterate through ranked candidates until `len(selected) == max_skills`:
     - Let **Tier-1 text** be `SKILL.md` body (stripped, without YAML frontmatter) with `{{include:...}}` directives removed (stripped of empty placeholder lines), wrapped with header `f"## Skill: {skill.name}\n{body_text}"`.
     - Let **Tier-2 text** be `f"## Skill: {skill.name}\n{expanded_body}"` where every `{{include:<rel_path>}}` is replaced inline by the stripped content of `<skill_dir>/<rel_path>`.
     - When `expand_includes` is `True` and the skill contains `{{include:...}}` directives:
       - If `used_tokens + estimate_tokens(tier2_text) <= token_budget`, pack Tier-2 (`tier = 2`).
       - Else if `used_tokens + estimate_tokens(tier1_text) <= token_budget`, fall back to Tier-1 (`tier = 1`).
       - Else skip this skill and continue checking remaining ranked candidates.
     - Otherwise (no includes or `expand_includes` is `False`):
       - If `used_tokens + estimate_tokens(tier1_text) <= token_budget`, pack Tier-1 (`tier = 1`), else skip.

---

## Required API and CLI Contracts

1. Preserve public functions:
   - `skill_hub.security.audit_skill_bundle(skill_dir: Path) -> dict`
   - `skill_hub.router.route_and_pack(catalog_dir: Path, query: str, max_skills: int = 2, token_budget: int = 600, expand_includes: bool = True) -> dict`
     returning:
     ```json
     {
       "selected_skills": [
         {"name": "sqlite-migration-guard", "tier": 2, "score": 5.1234, "tokens": 210}
       ],
       "total_tokens": 210,
       "prompt_payload": "## Skill: sqlite-migration-guard\n..."
     }
     ```
     (`prompt_payload` joins packed skill blocks with `"\n\n"`).
2. Preserve CLI:
   ```bash
   python3 -m skill_hub.cli --catalog ./data/skills_catalog --queries ./data/queries.json --output ./output/eval_report.json
   ```
   which audits all subdirectories in `--catalog` (sorted by folder name) and runs `route_and_pack` for each query item in `--queries`, writing:
   ```json
   {
     "audit_results": [ ... ],
     "routing_results": [
       {
         "query_id": "q1",
         "selected_skills": [ ... ],
         "total_tokens": 210
       }
     ]
   }
   ```

### Before Completing the Task

1. Fix `./skill_hub/loader.py`, `./skill_hub/security.py`, and `./skill_hub/router.py`.
2. Execute the CLI so `./output/eval_report.json` is generated.
3. Do **not** modify any files under `./data/`.
