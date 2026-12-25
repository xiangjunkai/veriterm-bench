from __future__ import annotations

import html
from typing import Any, Dict, List


def bind_tokens_and_render_html(
    y_lines: List[int],
    x_lines: List[int],
    cells: List[Dict[str, Any]],
    tokens: List[Dict[str, Any]],
) -> str:
    """Buggy binder: uses unrotated raw token boxes and naive (yc, xc) sort without baseline grouping."""
    for cell in cells:
        r0 = cell["row"]
        c0 = cell["col"]
        r1 = r0 + cell["rowspan"]
        c1 = c0 + cell["colspan"]
        x_lo, x_hi = x_lines[c0], x_lines[c1]
        y_lo, y_hi = y_lines[r0], y_lines[r1]

        matched = []
        for tok in tokens:
            bx0, by0, bx1, by1 = tok["bbox"]
            # Buggy: checks raw unrotated top-left corner and sorts by raw (by0, bx0)
            if x_lo <= bx0 <= x_hi and y_lo <= by0 <= y_hi:
                matched.append((by0, bx0, str(tok["text"]).strip()))

        matched.sort(key=lambda item: (item[0], item[1]))
        cell["text"] = " ".join(m[2] for m in matched if m[2])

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
