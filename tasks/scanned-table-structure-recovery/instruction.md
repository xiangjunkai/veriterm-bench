# Task: Scanned Table Topology and Spanning-Cell Structure Recovery

## Context

`./table_recover` is a Document AI post-OCR table structure recognition (TSR) package. Given a scanned grayscale PNG table image (`<stem>.png`) and OCR word bounding boxes extracted in the raw scan's pixel frame (`<stem>_ocr.json`), it reconstructs the table's row/column grid, merged spanning cells (`rowspan` / `colspan`), cell text, and canonical HTML representation.

On real-world rotated scans with uneven scanner shading, toner dropouts along borders, hierarchical merged headers, and multi-word/multi-line cells, the current implementation fails to detect table grids, splits merged headers into empty 1x1 cells, misaligns rotated OCR boxes, and scrambles word order when tokens on the same baseline exhibit slight vertical jitter.

All paths below are relative to the current working directory (`/workspace` inside Docker).

---

## Input Specification

For each document `<stem>` in `<input_dir>`:

1. **`<stem>.png`**: 8-bit grayscale (`L`) scanned image of a single bordered table:
   - Scan rotation skew lies within `[-6.0, +6.0]` degrees.
   - Background illumination varies spatially across the page (e.g., intensity `145..245` shading gradient plus mild sensor noise).
   - Horizontal and vertical ruling lines may contain small toner dropout gaps (up to `10` pixels) and omit interior segments wherever a cell spans multiple rows or columns.
2. **`<stem>_ocr.json`**:
   ```json
   {
     "document_id": "case_01",
     "image_width": 960,
     "image_height": 620,
     "tokens": [
       {"bbox": [124.0, 88.5, 196.0, 108.5], "text": "Operating"}
     ]
   }
   ```
   Every `bbox` `[x0, y0, x1, y1]` (`x` right, `y` down) is in the **raw rotated `<stem>.png` coordinate system**.

---

## Reconstruction Requirements

### 1. Illumination-Invariant Binarization and Deskewing
- Separate dark ink/ruling pixels from spatially varying background shading before extracting lines.
- Estimate the correction angle `estimated_skew_deg` (in degrees, `[-6.0, +6.0]`) that aligns the table's ruling lines horizontally and vertically when passed to `scipy.ndimage.rotate(image, estimated_skew_deg, reshape=False)` around image center `((W - 1) / 2.0, (H - 1) / 2.0)`.
- Transform OCR token coordinates by the **same rotation** around `((W - 1) / 2.0, (H - 1) / 2.0)` so token positions align with the deskewed grid.

### 2. Grid Extraction and `rowspan` / `colspan` Topology
- Recover the `R + 1` horizontal grid line coordinates `y_0 < y_1 < ... < y_R` and `C + 1` vertical grid line coordinates `x_0 < x_1 < ... < x_C` (`num_rows = R`, `num_cols = C`), bridging small toner gaps without merging adjacent text into fake grid lines.
- Reconstruct merged rectangular spanning cells (`row`, `col`, `rowspan`, `colspan`, `0`-indexed):
  - Whenever interior vertical ruling segments between column `c` and `c + 1` or interior horizontal ruling segments between row `r` and `r + 1` are absent, merge the connected elementary grid slots into their true spanning rectangle.
  - Every elementary slot `(r, c)` in `[0..R-1] x [0..C-1]` must be covered by **exactly one** cell (partition invariant), ordered row-major by `(row, col)`.

### 3. Baseline-Aware Reading Order & Canonical HTML
- Assign each rotated OCR token to the spanning cell containing its center (or maximum overlap).
- Within each cell:
  - Cluster tokens into horizontal text lines: sort tokens by vertical center `yc`, and group tokens into the current line while `abs(yc - line_mean_yc) <= 0.55 * median_token_height` (where `token_height = y1 - y0`).
  - Within each line, sort tokens left-to-right by horizontal center `xc`.
  - Join tokens across lines (top-to-bottom, left-to-right) with single ASCII spaces `" "` (collapse extra whitespace).
- Render canonical HTML `<table><tr>...</tr>...</table>` (no newlines or extra spaces between tags):
  - Emit one `<tr>` per row `r` in `0 .. num_rows - 1`.
  - Inside row `r`, emit `<td>` elements in ascending `col` order for cells anchored at `cell["row"] == r`.
  - Omit `rowspan` if `1`, otherwise include `rowspan="N"`; omit `colspan` if `1`, otherwise include `colspan="M"` (when both exceed `1`, format `<td rowspan="N" colspan="M">`).
  - Escape `&`, `<`, `>` in text content via `html.escape(text, quote=False)`.

---

## Required API and CLI Contracts

1. Preserve the Python function in `table_recover/pipeline.py`:
   ```python
   def recover_table(image_path: Path, ocr_json_path: Path) -> dict
   ```
   returning:
   ```json
   {
     "document_id": "case_01",
     "estimated_skew_deg": 3.2,
     "num_rows": 6,
     "num_cols": 5,
     "cells": [
       {"row": 0, "col": 0, "rowspan": 2, "colspan": 1, "text": "Segment"}
     ],
     "html": "<table><tr><td rowspan=\"2\">Segment</td>...</tr>...</table>"
   }
   ```
2. Preserve the CLI command:
   ```bash
   python3 -m table_recover.cli --input-dir ./data --output-dir ./output
   ```
   which writes `<output_dir>/<stem>_recovered.json` for every `<stem>_ocr.json` in `<input_dir>`, plus `<output_dir>/summary.json`:
   ```json
   {
     "tables_processed": 2,
     "documents": ["case_01", "case_02"]
   }
   ```

### Before Completing the Task

1. Fix the bugs inside `./table_recover/`.
2. Run the CLI against `./data` so `./output/case_01_recovered.json`, `./output/case_02_recovered.json`, and `./output/summary.json` are generated.
3. Do **not** modify any files inside `./data/`.
