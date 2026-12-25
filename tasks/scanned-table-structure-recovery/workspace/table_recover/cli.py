from __future__ import annotations

import argparse
import json
from pathlib import Path

from table_recover.pipeline import recover_table


def main() -> None:
    parser = argparse.ArgumentParser(description="Recover structured tables from rotated scans.")
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    ocr_files = sorted(args.input_dir.glob("*_ocr.json"))
    docs = []
    for ocr_path in ocr_files:
        stem = ocr_path.name[: -len("_ocr.json")]
        img_path = args.input_dir / f"{stem}.png"
        result = recover_table(img_path, ocr_path)
        docs.append(result["document_id"])
        out_file = args.output_dir / f"{stem}_recovered.json"
        out_file.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    summary = {"tables_processed": len(docs), "documents": docs}
    (args.output_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
