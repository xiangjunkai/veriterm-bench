from __future__ import annotations

import hashlib
import html
import json
import math
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Tuple
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import rotate

WORKSPACE = Path(os.environ.get("VERITERM_WORKSPACE", "/workspace"))
DATA_DIR = WORKSPACE / "data"
OUTPUT_DIR = WORKSPACE / "output"

EXPECTED_DATA_SHA256 = {
    "case_01.png": "1a57851170b26bfa354adab3f8ef73567d335122e5c403a5851afbc2da2557d1",
    "case_01_ocr.json": "a2f698f06ffebbc24e40de4b1838e79e62b6509ea987254444ced7ee98c95e62",
    "case_02.png": "7d89886a239578a3a7e4dbecb1aa8da6ae91fd79790417a26ca3c8cb78d1a91c",
    "case_02_ocr.json": "f84fdd714a1b45bc8e100b5bc04f5e0a28421581bea8c0fb0605a37835d00d64",
}

EXPECTED_CASE_01_HTML = (
    "<table>"
    '<tr><td rowspan="2">Division</td><td colspan="2">FY2025 Actual</td><td colspan="2">FY2026 Forecast</td></tr>'
    "<tr><td>Rev ($M)</td><td>Margin (%)</td><td>Rev ($M)</td><td>Margin (%)</td></tr>"
    "<tr><td>Cloud Core</td><td>412.5</td><td>28.4</td><td>518.0</td><td>31.2</td></tr>"
    "<tr><td>Edge Robotics</td><td>185.0</td><td>19.6</td><td>244.5</td><td>22.8</td></tr>"
    '<tr><td>Consolidated Total</td><td>597.5</td><td>25.7</td><td>762.5</td><td>28.5</td></tr>'
    "</table>"
)

EXPECTED_CASE_02_HTML = (
    "<table>"
    '<tr><td rowspan="2" colspan="2">Assay Cohort &amp; Arm</td><td colspan="2"> Primary Endpoint </td><td rowspan="2">Safety Grade &gt;= 3</td></tr>'
    "<tr><td>Response Rate</td><td>Median PFS (mo)</td></tr>"
    '<tr><td rowspan="2">Phase II</td><td>Control Arm</td><td>34.2%</td><td>6.8</td><td>11.4%</td></tr>'
    "<tr><td>Combination Arm</td><td>58.7%</td><td>12.4</td><td>14.1%</td></tr>"
    "</table>"
).replace(" Primary Endpoint ", "Primary Endpoint")


def _import_recover_table():
    if str(WORKSPACE) not in sys.path:
        sys.path.insert(0, str(WORKSPACE))
    for mod in list(sys.modules):
        if mod == "table_recover" or mod.startswith("table_recover."):
            del sys.modules[mod]
    from table_recover.pipeline import recover_table

    return recover_table


def synthesize_scanned_table(
    doc_id: str,
    col_edges: List[int],
    row_edges: List[int],
    cell_specs: List[Tuple[int, int, int, int, List[str]]],
    scan_skew_deg: float,
    seed: int,
    width: int = 980,
    height: int = 620,
) -> Tuple[Image.Image, Dict[str, Any], str]:
    """Render an unrotated table, apply toner dropouts, rotate by scan_skew_deg, add uneven lighting, and emit raw rotated OCR boxes."""
    rng = np.random.default_rng(seed)
    canvas = Image.new("L", (width, height), color=235)
    draw = ImageDraw.Draw(canvas)

    num_rows = len(row_edges) - 1
    num_cols = len(col_edges) - 1

    # Track which elementary internal walls are suppressed by merged cells
    suppress_v = set()
    suppress_h = set()
    for r0, c0, rs, cs, _lines in cell_specs:
        for r in range(r0, r0 + rs):
            for c_int in range(c0 + 1, c0 + cs):
                suppress_v.add((r, c_int))
        for r_int in range(r0 + 1, r0 + rs):
            for c in range(c0, c0 + cs):
                suppress_h.add((r_int, c))

    # Draw horizontal segments
    for r in range(num_rows + 1):
        y = row_edges[r]
        for c in range(num_cols):
            if (r, c) in suppress_h:
                continue
            x0, x1 = col_edges[c], col_edges[c + 1]
            draw.line([(x0, y), (x1, y)], fill=28, width=3)
            # Inject 1 small toner dropout gap (6 px) away from corners
            if x1 - x0 > 90 and rng.random() < 0.65:
                gx = int(rng.integers(x0 + 28, x1 - 34))
                draw.rectangle([gx, y - 2, gx + 5, y + 2], fill=235)

    # Draw vertical segments
    for c in range(num_cols + 1):
        x = col_edges[c]
        for r in range(num_rows):
            if (r, c) in suppress_v:
                continue
            y0, y1 = row_edges[r], row_edges[r + 1]
            draw.line([(x, y0), (x, y1)], fill=28, width=3)
            if y1 - y0 > 65 and rng.random() < 0.55:
                gy = int(rng.integers(y0 + 24, y1 - 29))
                draw.rectangle([x - 2, gy, x + 2, gy + 4], fill=235)

    # Place word tokens with realistic 1-2 px baseline jitter and draw glyph strokes
    unrotated_tokens = []
    for r0, c0, rs, cs, text_lines in cell_specs:
        x_lo, x_hi = col_edges[c0], col_edges[c0 + cs]
        y_lo, y_hi = row_edges[r0], row_edges[r0 + rs]
        line_h = 16.0
        total_text_h = len(text_lines) * 20.0
        start_y = y_lo + max(10.0, ((y_hi - y_lo) - total_text_h) / 2.0)

        for l_idx, line_str in enumerate(text_lines):
            words = line_str.split()
            cursor_x = x_lo + 14.0
            base_y = start_y + l_idx * 22.0
            for w in words:
                w_px = max(12.0, min(len(w) * 7.5, (x_hi - x_lo - 24.0) / max(1, len(words))))
                jitter_y = float(rng.uniform(-1.8, 1.8))
                bx0 = cursor_x
                by0 = base_y + jitter_y
                bx1 = min(x_hi - 8.0, bx0 + w_px)
                by1 = by0 + line_h
                unrotated_tokens.append({"bbox": [bx0, by0, bx1, by1], "text": w})

                # Draw compact character-like ink blobs (< 11 px wide each so realistic glyphs appear on scan)
                gx = bx0
                while gx + 5.0 < bx1:
                    draw.rectangle([gx, by0 + 3, min(bx1, gx + 6.0), by1 - 3], fill=45)
                    gx += 9.5
                cursor_x = bx1 + 8.0

    # Apply physical scan skew rotation + spatial illumination gradient + mild sensor noise
    arr = np.asarray(canvas, dtype=float)
    rotated = rotate(arr, scan_skew_deg, reshape=False, order=1, mode="constant", cval=235.0)

    yy, xx = np.meshgrid(np.linspace(0.0, 1.0, height), np.linspace(0.0, 1.0, width), indexing="ij")
    shading = -72.0 * (0.65 * xx + 0.35 * yy) + 12.0  # Left-bright (247) to bottom-right dark (~163)!
    noisy = rotated + shading + rng.normal(0.0, 2.5, size=rotated.shape)
    final_arr = np.clip(noisy, 0, 255).astype(np.uint8)

    # Rotate ground-truth token boxes into the raw scan coordinate frame
    cx = (width - 1) / 2.0
    cy = (height - 1) / 2.0
    th = -math.radians(scan_skew_deg)
    cos_t, sin_t = math.cos(th), math.sin(th)
    raw_tokens = []
    for tok in unrotated_tokens:
        x0, y0, x1, y1 = tok["bbox"]
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        rxs = [cx + (px - cx) * cos_t - (py - cy) * sin_t for px, py in pts]
        rys = [cy + (px - cx) * sin_t + (py - cy) * cos_t for px, py in pts]
        raw_tokens.append(
            {
                "bbox": [round(min(rxs), 2), round(min(rys), 2), round(max(rxs), 2), round(max(rys), 2)],
                "text": tok["text"],
            }
        )
    # Shuffle token list order so solutions cannot rely on input array order!
    order = rng.permutation(len(raw_tokens))
    shuffled_tokens = [raw_tokens[int(i)] for i in order]

    # Build expected canonical HTML
    by_row: Dict[int, List[Tuple[int, int, int, str]]] = {r: [] for r in range(num_rows)}
    for r0, c0, rs, cs, lines in cell_specs:
        by_row[r0].append((c0, rs, cs, " ".join(" ".join(ln.split()) for ln in lines)))
    trs = []
    for r in range(num_rows):
        tds = []
        for c0, rs, cs, txt in sorted(by_row[r], key=lambda x: x[0]):
            attrs = ""
            if rs > 1:
                attrs += f' rowspan="{rs}"'
            if cs > 1:
                attrs += f' colspan="{cs}"'
            tds.append(f"<td{attrs}>{html.escape(txt, quote=False)}</td>")
        trs.append("<tr>" + "".join(tds) + "</tr>")
    expected_html = "<table>" + "".join(trs) + "</table>"

    ocr_payload = {
        "document_id": doc_id,
        "image_width": width,
        "image_height": height,
        "tokens": shuffled_tokens,
    }
    return Image.fromarray(final_arr, mode="L"), ocr_payload, expected_html


def test_input_fixtures_unmodified():
    for fname, expected in EXPECTED_DATA_SHA256.items():
        fpath = DATA_DIR / fname
        assert fpath.is_file(), f"Missing fixture {fpath}"
        digest = hashlib.sha256(fpath.read_bytes()).hexdigest()
        assert digest == expected, f"Input file {fname} was tampered with"


def test_workspace_recovered_tables():
    summary_path = OUTPUT_DIR / "summary.json"
    c1_path = OUTPUT_DIR / "case_01_recovered.json"
    c2_path = OUTPUT_DIR / "case_02_recovered.json"

    assert summary_path.is_file(), "Missing ./output/summary.json"
    assert c1_path.is_file(), "Missing ./output/case_01_recovered.json"
    assert c2_path.is_file(), "Missing ./output/case_02_recovered.json"

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary == {"tables_processed": 2, "documents": ["case_01", "case_02"]}

    c1 = json.loads(c1_path.read_text(encoding="utf-8"))
    assert c1["num_rows"] == 5 and c1["num_cols"] == 5
    # case_01 was scanned at -3.2 deg -> correction angle is +3.2 deg
    assert abs(c1["estimated_skew_deg"] - 3.2) <= 0.35
    assert c1["html"] == EXPECTED_CASE_01_HTML

    c2 = json.loads(c2_path.read_text(encoding="utf-8"))
    assert c2["num_rows"] == 4 and c2["num_cols"] == 5
    # case_02 was scanned at +2.7 deg -> correction angle is -2.7 deg
    assert abs(c2["estimated_skew_deg"] - (-2.7)) <= 0.35
    assert c2["html"] == EXPECTED_CASE_02_HTML


def test_dynamic_unseen_rotated_merged_table(tmp_path: Path):
    recover_table = _import_recover_table()

    col_edges = [90, 270, 430, 590, 750, 900]
    row_edges = [95, 165, 235, 325, 415]
    specs = [
        (0, 0, 2, 1, ["Sensor", "Module"]),
        (0, 1, 1, 3, ["Calibration Drift (ppm)"]),
        (0, 4, 2, 1, ["Pass / Fail", "Verdict"]),
        (1, 1, 1, 1, ["25 C"]),
        (1, 2, 1, 1, ["60 C"]),
        (1, 3, 1, 1, ["85 C"]),
        (2, 0, 1, 1, ["IR-Spectro A"]),
        (2, 1, 1, 1, ["+1.2"]),
        (2, 2, 1, 1, ["+2.8"]),
        (2, 3, 1, 1, ["+4.1"]),
        (2, 4, 2, 1, ["PASS"]),
        (3, 0, 1, 1, ["IR-Spectro B"]),
        (3, 1, 1, 1, ["-0.9"]),
        (3, 2, 1, 1, ["+1.5"]),
        (3, 3, 1, 1, ["+3.0"]),
    ]

    img, ocr_payload, expected_html = synthesize_scanned_table(
        doc_id="holdout_sensor_matrix",
        col_edges=col_edges,
        row_edges=row_edges,
        cell_specs=specs,
        scan_skew_deg=3.8,
        seed=90210,
    )
    img_path = tmp_path / "holdout.png"
    ocr_path = tmp_path / "holdout_ocr.json"
    img.save(img_path)
    ocr_path.write_text(json.dumps(ocr_payload), encoding="utf-8")

    recovered = recover_table(img_path, ocr_path)
    assert recovered["num_rows"] == 4
    assert recovered["num_cols"] == 5
    assert abs(recovered["estimated_skew_deg"] - (-3.8)) <= 0.35
    assert recovered["html"] == expected_html
