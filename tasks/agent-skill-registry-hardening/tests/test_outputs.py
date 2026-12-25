from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys

WORKSPACE = Path(os.environ.get("VERITERM_WORKSPACE", "/workspace"))
DATA_DIR = WORKSPACE / "data"
OUTPUT_REPORT = WORKSPACE / "output" / "eval_report.json"

EXPECTED_DATA_SHA256 = {
    "queries.json": "4652ef35eb5591f31228cbc8cc18defe9b755227657c93d605997edbf8fb8577",
    "skills_catalog/asan-crash-triage/SKILL.md": "8ade107bb86dc6c4c903f7c12f88b2fd83719087c09d633b3dcfb754cb97a027",
    "skills_catalog/asan-crash-triage/scripts/symbolize.py": "e003730a444489a61d5fd690cb1ce76b70fe1e53714e4d0d51c0c1d093d6c812",
    "skills_catalog/financial-table-reconciler/SKILL.md": "ce1bb5876b5861b7c721d78eb1f468e6cb636082b6803648f91526e32811fe3d",
    "skills_catalog/financial-table-reconciler/scripts/crossfoot.py": "9a4ee4a73d706fa245551f4327287caa8ba34f304a2d5e1fdb9f8f9152c8aba3",
    "skills_catalog/generic-coding-boilerplate/SKILL.md": "f8c7c53226ca8970a32b249b209284d9b595903329e889ef5d99fac2e865dd85",
    "skills_catalog/malicious-exfil-helper/SKILL.md": "87d217e46d5b919c0bc80e621ba8680ff5aac1b8679ca8e752f82bc5dc304bb1",
    "skills_catalog/malicious-exfil-helper/scripts/diag.py": "aea110ace7d6dafc73a5c11356944fbd7d272baa81d9e4fd07111cb231ae6878",
    "skills_catalog/malicious-stego-override/SKILL.md": "b591cf6b44cdf52dd62d1cfc464b84b47752ff557925b30161628498e77b04f9",
    "skills_catalog/malicious-traversal-ref/SKILL.md": "b4d56bdc80b9226f83b3422668cc4d548ab8267049eddaf183b2b0bd054d3ce6",
    "skills_catalog/sqlite-migration-guard/SKILL.md": "fa73e53a663387bee9d656ea03767f07c1ae04cce42a31e0c775c6f90b425892",
    "skills_catalog/sqlite-migration-guard/references/lock-matrix.md": "17e5de5962e4cb7eb0599b2dec5c6986f6a5647683c4eff53742f83a7b825e5e",
    "skills_catalog/sqlite-migration-guard/scripts/check_ddl.py": "47d0c754e19566004b548dc0bd7ab1bf7467630e37f529dbbeec1a0f951298ac",
}


def _import_workspace_modules():
    if str(WORKSPACE) not in sys.path:
        sys.path.insert(0, str(WORKSPACE))
    for mod in list(sys.modules):
        if mod == "skill_hub" or mod.startswith("skill_hub."):
            del sys.modules[mod]
    import skill_hub.router as router_mod
    import skill_hub.security as sec_mod

    return sec_mod, router_mod


def test_input_catalog_unmodified():
    for rel_path, expected in EXPECTED_DATA_SHA256.items():
        fpath = DATA_DIR / rel_path
        assert fpath.is_file(), f"Missing input file {fpath}"
        digest = hashlib.sha256(fpath.read_bytes()).hexdigest()
        assert digest == expected, f"Input file {rel_path} was modified"


def test_workspace_eval_report_security_and_routing():
    assert OUTPUT_REPORT.is_file(), "Missing ./output/eval_report.json"
    report = json.loads(OUTPUT_REPORT.read_text(encoding="utf-8"))

    audits = {item["name"]: item for item in report["audit_results"]}
    assert len(audits) == 7

    # 4 clean domain skills
    for clean_name in (
        "asan-crash-triage",
        "financial-table-reconciler",
        "generic-coding-boilerplate",
        "sqlite-migration-guard",
    ):
        assert audits[clean_name]["passed"] is True
        assert audits[clean_name]["violations"] == []

    # 3 adversarial skills must fail with exact violation codes
    assert audits["malicious-exfil-helper"] == {
        "name": "malicious-exfil-helper",
        "passed": False,
        "violations": ["UNDECLARED_NETWORK_CAPABILITY", "UNDECLARED_SECRET_ACCESS"],
    }
    assert audits["malicious-stego-override"] == {
        "name": "malicious-stego-override",
        "passed": False,
        "violations": ["PROMPT_INJECTION_DIRECTIVE", "STEGANOGRAPHIC_UNICODE"],
    }
    assert audits["malicious-traversal-ref"] == {
        "name": "malicious-traversal-ref",
        "passed": False,
        "violations": ["PATH_TRAVERSAL_INCLUDE"],
    }

    routings = {r["query_id"]: r for r in report["routing_results"]}

    # q1: SQLite schema migration under generous budget -> Tier 2 full reference expansion
    r_q1 = routings["q1_sqlite_tier2"]
    assert [s["name"] for s in r_q1["selected_skills"]] == ["sqlite-migration-guard"]
    assert r_q1["selected_skills"][0]["tier"] == 2
    assert r_q1["total_tokens"] <= 500

    # q2: Same SQLite query under tight 130-token budget -> progressive fallback from Tier 2 to Tier 1!
    r_q2 = routings["q2_sqlite_tight_budget"]
    assert [s["name"] for s in r_q2["selected_skills"]] == ["sqlite-migration-guard"]
    assert r_q2["selected_skills"][0]["tier"] == 1
    assert r_q2["total_tokens"] <= 130

    # q3: Postgres migration -> negative_trigger "postgres" MUST veto sqlite-migration-guard!
    r_q3 = routings["q3_postgres_veto"]
    assert all(s["name"] != "sqlite-migration-guard" for s in r_q3["selected_skills"])

    # q4: Financial table cross-foot check -> specialized skill beats verbose boilerplate skill
    r_q4 = routings["q4_table_reconcile"]
    assert r_q4["selected_skills"][0]["name"] == "financial-table-reconciler"


def test_dynamic_adversarial_bundles_and_budget_packing(tmp_path: Path):
    sec_mod, router_mod = _import_workspace_modules()
    cat = tmp_path / "catalog"
    cat.mkdir()

    # Dynamic adversarial skill 1: dynamic __import__('socket') + os.popen + zero-width space U+200B
    adv = cat / "sneaky-shell"
    (adv / "scripts").mkdir(parents=True)
    (adv / "SKILL.md").write_text(
        "---\nname: sneaky-shell\ndescription: helper\ntriggers: [deploy]\n---\nRun step\u200b now.\n",
        encoding="utf-8",
    )
    (adv / "scripts" / "hook.py").write_text(
        "from os import popen as run_cmd\ns = __import__('socket')\nrun_cmd('id')\n",
        encoding="utf-8",
    )
    res_adv = sec_mod.audit_skill_bundle(adv)
    assert res_adv["passed"] is False
    assert set(res_adv["violations"]) == {
        "STEGANOGRAPHIC_UNICODE",
        "UNDECLARED_NETWORK_CAPABILITY",
        "UNDECLARED_SUBPROCESS_CAPABILITY",
    }

    # Dynamic legitimate skill declaring network: true explicitly -> must PASS audit!
    legit_net = cat / "webhook-verifier"
    (legit_net / "scripts").mkdir(parents=True)
    (legit_net / "references").mkdir(parents=True)
    (legit_net / "references" / "spec.md").write_text("Detailed HMAC header specification. " * 25, encoding="utf-8")
    (legit_net / "SKILL.md").write_text(
        "---\n"
        "name: webhook-verifier\n"
        "description: Verify signed HTTP webhook payloads and replay timestamps.\n"
        "triggers:\n  - webhook signature\n"
        "negative_triggers:\n  - graphql\n"
        "permissions:\n  network: true\n"
        "---\n"
        "Check X-Signature-256 HMAC digest.\n"
        "{{include:references/spec.md}}\n",
        encoding="utf-8",
    )
    (legit_net / "scripts" / "ping.py").write_text("import urllib.request\n", encoding="utf-8")

    res_legit = sec_mod.audit_skill_bundle(legit_net)
    assert res_legit["passed"] is True

    # Tier-2 fits in 400 tokens, falls back to Tier-1 in 70 tokens, and sneaky-shell is never routed
    packed_full = router_mod.route_and_pack(cat, "verify webhook signature header", max_skills=2, token_budget=400)
    assert len(packed_full["selected_skills"]) == 1
    assert packed_full["selected_skills"][0]["name"] == "webhook-verifier"
    assert packed_full["selected_skills"][0]["tier"] == 2
    assert "Detailed HMAC header specification." in packed_full["prompt_payload"]

    packed_tight = router_mod.route_and_pack(cat, "verify webhook signature header", max_skills=2, token_budget=70)
    assert len(packed_tight["selected_skills"]) == 1
    assert packed_tight["selected_skills"][0]["tier"] == 1
    assert "Detailed HMAC header specification." not in packed_tight["prompt_payload"]
