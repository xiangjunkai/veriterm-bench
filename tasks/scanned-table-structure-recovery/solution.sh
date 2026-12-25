#!/usr/bin/env bash
set -euo pipefail

cat << 'EOF' > table_recover/preprocess.py
from __future__ import annotations

import math
from typing import Any, Dict, List
import numpy as np
from scipy.ndimage import gaussian_filter, rotate


def binarize_scan(gray: np.ndarray) -> np.ndarray:
    """Local background illumination normalization for shaded document scans."""
    bg = gaussian_filter(gray.astype(float), sigma=28.0, mode="nearest")
    contrast = bg - gray.astype(float)
    return (contrast > 22.0).astype(np.uint8)


def estimate_correction_angle(binary_ink: np.ndarray) -> float:
    # Coarse search in [-6.0, +6.0] at 0.5 deg, then fine search at 0.05 deg
    best_angle = 0.0
    best_score = -1.0
    for angle in np.linspace(-6.0, 6.0, 25):
        rot = rotate(binary_ink.astype(float), float(angle), reshape=False, order=1, mode="constant", cval=0.0)
        score = float(np.var(np.sum(rot, axis=1)) + np.var(np.sum(rot, axis=0)))
        if score > best_score:
            best_score = score
            best_angle = float(angle)

    fine_best = best_angle
    for angle in np.linspace(best_angle - 0.6, best_angle + 0.6, 25):
        rot = rotate(binary_ink.astype(float), float(angle), reshape=False, order=1, mode="constant", cval=0.0)
        score = float(np.var(np.sum(rot, axis=1)) + np.var(np.sum(rot, axis=0)))
        if score > best_score:
            best_score = score
            fine_best = float(angle)

    return fine_best


def deskew_binary(binary_ink: np.ndarray, correction_deg: float) -> np.ndarray:
    rot = rotate(binary_ink.astype(float), correction_deg, reshape=False, order=1, mode="constant", cval=0.0)
    return (rot > 0.35).astype(np.uint8)


def rotate_ocr_tokens(
    tokens: List[Dict[str, Any]],
    width: int,
    height: int,
    correction_deg: float,
) -> List[Dict[str, Any]]:
    cx = (width - 1) / 2.0
    cy = (height - 1) / 2.0
    theta = -math.radians(correction_deg)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)

    transformed: List[Dict[str, Any]] = []
    for tok in tokens:
        x0, y0, x1, y1 = [float(v) for v in tok["bbox"]]
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        xs, ys = [], []
        for px, py in corners:
            rx = cx + (px - cx) * cos_t - (py - cy) * sin_t
            ry = cy + (px - cx) * sin_t + (py - cy) * cos_t
            xs.append(rx)
            ys.append(ry)
        transformed.append(
            {
                "bbox": [min(xs), min(ys), max(xs), max(ys)],
                "xc": sum(xs) / 4.0,
                "yc": sum(ys) / 4.0,
                "height": max(1.0, y1 - y0),
                "text": str(tok["text"]),
            }
        )
    return transformed
EOF

cat << 'EOF' > table_recover/topology.py
from __future__ import annotations

from typing import Dict, List, Tuple
import numpy as np
from scipy.ndimage import binary_closing, binary_dilation, binary_opening


def _cluster_1d(indices: np.ndarray, min_gap: int = 14) -> List[int]:
    if len(indices) == 0:
        return []
    groups: List[List[int]] = [[int(indices[0])]]
    for idx in indices[1:]:
        if int(idx) - groups[-1][-1] <= min_gap:
            groups[-1].append(int(idx))
        else:
            groups.append([int(idx)])
    return [int(round(sum(g) / len(g))) for g in groups]


def extract_grid_and_cells(
    deskewed_ink: np.ndarray,
) -> Tuple[List[int], List[int], List[Dict[str, int]]]:
    ink = deskewed_ink > 0
    # Slight orthogonal thickening absorbs 1px residual tilt before directional opening erases text glyphs
    h_seed = binary_dilation(ink, structure=np.ones((3, 1), dtype=bool))
    h_open = binary_opening(h_seed, structure=np.ones((1, 24), dtype=bool))
    h_mask = binary_closing(h_open, structure=np.ones((3, 21), dtype=bool))

    v_seed = binary_dilation(ink, structure=np.ones((1, 3), dtype=bool))
    v_open = binary_opening(v_seed, structure=np.ones((24, 1), dtype=bool))
    v_mask = binary_closing(v_open, structure=np.ones((21, 3), dtype=bool))

    # Bound table extent via outer border envelope
    v_cols_any = np.where(np.sum(v_mask, axis=0) > 25)[0]
    h_rows_any = np.where(np.sum(h_mask, axis=1) > 25)[0]
    if len(v_cols_any) < 2 or len(h_rows_any) < 2:
        return [], [], []

    table_w = max(40, int(v_cols_any[-1] - v_cols_any[0]))
    table_h = max(40, int(h_rows_any[-1] - h_rows_any[0]))

    y_candidates = np.where(np.sum(h_mask, axis=1) >= table_w * 0.18)[0]
    x_candidates = np.where(np.sum(v_mask, axis=0) >= table_h * 0.18)[0]

    y_lines = _cluster_1d(y_candidates, min_gap=14)
    x_lines = _cluster_1d(x_candidates, min_gap=14)

    num_rows = max(0, len(y_lines) - 1)
    num_cols = max(0, len(x_lines) - 1)
    if num_rows == 0 or num_cols == 0:
        return y_lines, x_lines, []

    h_img, w_img = deskewed_ink.shape

    def has_h_segment(r_idx: int, c_idx: int) -> bool:
        if r_idx == 0 or r_idx == num_rows:
            return True
        y = y_lines[r_idx]
        x0 = x_lines[c_idx] + 6
        x1 = x_lines[c_idx + 1] - 6
        if x1 <= x0:
            x0, x1 = x_lines[c_idx], x_lines[c_idx + 1]
        strip = h_mask[max(0, y - 5) : min(h_img, y + 6), max(0, x0) : min(w_img, x1)]
        if strip.size == 0:
            return False
        return float(np.mean(np.any(strip, axis=0))) >= 0.50

    def has_v_segment(r_idx: int, c_idx: int) -> bool:
        if c_idx == 0 or c_idx == num_cols:
            return True
        x = x_lines[c_idx]
        y0 = y_lines[r_idx] + 6
        y1 = y_lines[r_idx + 1] - 6
        if y1 <= y0:
            y0, y1 = y_lines[r_idx], y_lines[r_idx + 1]
        strip = v_mask[max(0, y0) : min(h_img, y1), max(0, x - 5) : min(w_img, x + 6)]
        if strip.size == 0:
            return False
        return float(np.mean(np.any(strip, axis=1))) >= 0.50

    visited = np.zeros((num_rows, num_cols), dtype=bool)
    cells: List[Dict[str, int]] = []
    for r in range(num_rows):
        for c in range(num_cols):
            if visited[r, c]:
                continue
            c_end = c + 1
            while c_end < num_cols and not visited[r, c_end] and not has_v_segment(r, c_end):
                c_end += 1
            r_end = r + 1
            while r_end < num_rows:
                can_expand = True
                for cc in range(c, c_end):
                    if visited[r_end, cc] or has_h_segment(r_end, cc):
                        can_expand = False
                        break
                if not can_expand:
                    break
                r_end += 1
            visited[r:r_end, c:c_end] = True
            cells.append(
                {
                    "row": r,
                    "col": c,
                    "rowspan": r_end - r,
                    "colspan": c_end - c,
                }
            )
    return y_lines, x_lines, cells
EOF

cat << 'EOF' > table_recover/binder.py
from __future__ import annotations

import html
from typing import Any, Dict, List
import numpy as np


def _assemble_cell_text(cell_tokens: List[Dict[str, Any]], median_h: float) -> str:
    if not cell_tokens:
        return ""
    by_y = sorted(cell_tokens, key=lambda t: float(t["yc"]))
    lines: List[List[Dict[str, Any]]] = [[by_y[0]]]
    tol = 0.55 * median_h
    for tok in by_y[1:]:
        curr_line = lines[-1]
        mean_yc = sum(float(x["yc"]) for x in curr_line) / len(curr_line)
        if abs(float(tok["yc"]) - mean_yc) <= tol:
            curr_line.append(tok)
        else:
            lines.append([tok])

    words: List[str] = []
    for line in lines:
        line.sort(key=lambda t: float(t["xc"]))
        for tok in line:
            cleaned = " ".join(str(tok["text"]).split())
            if cleaned:
                words.append(cleaned)
    return " ".join(words)


def bind_tokens_and_render_html(
    y_lines: List[int],
    x_lines: List[int],
    cells: List[Dict[str, Any]],
    rotated_tokens: List[Dict[str, Any]],
) -> str:
    if rotated_tokens:
        median_h = float(np.median([float(t.get("height", 16.0)) for t in rotated_tokens]))
    else:
        median_h = 16.0

    buckets: List[List[Dict[str, Any]]] = [[] for _ in cells]
    for tok in rotated_tokens:
        xc = float(tok["xc"])
        yc = float(tok["yc"])
        best_idx = -1
        best_dist = float("inf")
        for idx, cell in enumerate(cells):
            r0, c0 = cell["row"], cell["col"]
            x_lo, x_hi = x_lines[c0], x_lines[c0 + cell["colspan"]]
            y_lo, y_hi = y_lines[r0], y_lines[r0 + cell["rowspan"]]
            if x_lo <= xc <= x_hi and y_lo <= yc <= y_hi:
                best_idx = idx
                break
            dx = 0.0 if x_lo <= xc <= x_hi else min(abs(xc - x_lo), abs(xc - x_hi))
            dy = 0.0 if y_lo <= yc <= y_hi else min(abs(yc - y_lo), abs(yc - y_hi))
            d = dx + dy
            if d < best_dist and d <= 8.0:
                best_dist = d
                best_idx = idx
        if best_idx >= 0:
            buckets[best_idx].append(tok)

    for idx, cell in enumerate(cells):
        cell["text"] = _assemble_cell_text(buckets[idx], median_h)

    num_rows = max(0, len(y_lines) - 1)
    by_row: Dict[int, List[Dict[str, Any]]] = {r: [] for r in range(num_rows)}
    for cell in cells:
        by_row[cell["row"]].append(cell)

    tr_parts: List[str] = []
    for r in range(num_rows):
        row_cells = sorted(by_row[r], key=lambda c: c["col"])
        td_parts: List[str] = []
        for c in row_cells:
            attrs = ""
            if c["rowspan"] > 1:
                attrs += f' rowspan="{c["rowspan"]}"'
            if c["colspan"] > 1:
                attrs += f' colspan="{c["colspan"]}"'
            escaped = html.escape(c.get("text", ""), quote=False)
            td_parts.append(f"<td{attrs}>{escaped}</td>")
        tr_parts.append("<tr>" + "".join(td_parts) + "</tr>")
    return "<table>" + "".join(tr_parts) + "</table>"
EOF

cat << 'EOF' > table_recover/pipeline.py
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict
import numpy as np
from PIL import Image

from table_recover.binder import bind_tokens_and_render_html
from table_recover.preprocess import (
    binarize_scan,
    deskew_binary,
    estimate_correction_angle,
    rotate_ocr_tokens,
)
from table_recover.topology import extract_grid_and_cells


def recover_table(image_path: Path, ocr_json_path: Path) -> Dict[str, Any]:
    gray = np.asarray(Image.open(image_path).convert("L"), dtype=float)
    ocr_meta = json.loads(ocr_json_path.read_text(encoding="utf-8"))

    binary = binarize_scan(gray)
    skew_deg = estimate_correction_angle(binary)
    deskewed = deskew_binary(binary, skew_deg)

    y_lines, x_lines, cells = extract_grid_and_cells(deskewed)
    rot_tokens = rotate_ocr_tokens(
        ocr_meta["tokens"],
        width=gray.shape[1],
        height=gray.shape[0],
        correction_deg=skew_deg,
    )
    html_str = bind_tokens_and_render_html(y_lines, x_lines, cells, rot_tokens)

    return {
        "document_id": ocr_meta["document_id"],
        "estimated_skew_deg": round(float(skew_deg), 3),
        "num_rows": max(0, len(y_lines) - 1),
        "num_cols": max(0, len(x_lines) - 1),
        "cells": cells,
        "html": html_str,
    }
EOF

PY_BIN="${VERITERM_PYTHON:-python3}"
"$PY_BIN" -m table_recover.cli --input-dir ./data --output-dir ./output
