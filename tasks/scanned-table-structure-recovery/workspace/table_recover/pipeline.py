from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict
import numpy as np
from PIL import Image

from table_recover.binder import bind_tokens_and_render_html
from table_recover.preprocess import binarize_scan, deskew_binary, estimate_correction_angle
from table_recover.topology import extract_grid_and_cells


def recover_table(image_path: Path, ocr_json_path: Path) -> Dict[str, Any]:
    gray = np.asarray(Image.open(image_path).convert("L"), dtype=float)
    ocr_meta = json.loads(ocr_json_path.read_text(encoding="utf-8"))

    binary = binarize_scan(gray)
    skew_deg = estimate_correction_angle(binary)
    deskewed = deskew_binary(binary, skew_deg)

    y_lines, x_lines, cells = extract_grid_and_cells(deskewed)
    html_str = bind_tokens_and_render_html(y_lines, x_lines, cells, ocr_meta["tokens"])

    return {
        "document_id": ocr_meta["document_id"],
        "estimated_skew_deg": round(float(skew_deg), 3),
        "num_rows": max(0, len(y_lines) - 1),
        "num_cols": max(0, len(x_lines) - 1),
        "cells": cells,
        "html": html_str,
    }
