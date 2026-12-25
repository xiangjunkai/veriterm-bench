from __future__ import annotations

import argparse
import json
from pathlib import Path

from skill_hub.router import route_and_pack
from skill_hub.security import audit_skill_bundle


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit and route SKILL.md catalog.")
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--queries", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    audits = []
    for skill_dir in sorted(p for p in args.catalog.iterdir() if p.is_dir() and (p / "SKILL.md").is_file()):
        audits.append(audit_skill_bundle(skill_dir))

    queries = json.loads(args.queries.read_text(encoding="utf-8"))
    routings = []
    for q in queries:
        res = route_and_pack(
            catalog_dir=args.catalog,
            query=q["query"],
            max_skills=int(q.get("max_skills", 2)),
            token_budget=int(q.get("token_budget", 600)),
            expand_includes=bool(q.get("expand_includes", True)),
        )
        routings.append(
            {
                "query_id": q["id"],
                "selected_skills": res["selected_skills"],
                "total_tokens": res["total_tokens"],
            }
        )

    report = {"audit_results": audits, "routing_results": routings}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
