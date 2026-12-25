from __future__ import annotations

from typing import Dict, List, Tuple
import numpy as np
from scipy.ndimage import binary_opening


def _cluster_1d(indices: np.ndarray, min_gap: int = 12) -> List[int]:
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
    """Buggy topology extractor: no gap closing and emits only 1x1 elementary cells."""
    h_mask = binary_opening(deskewed_ink > 0, structure=np.ones((1, 45), dtype=bool))
    v_mask = binary_opening(deskewed_ink > 0, structure=np.ones((45, 1), dtype=bool))

    y_candidates = np.where(np.sum(h_mask, axis=1) > deskewed_ink.shape[1] * 0.25)[0]
    x_candidates = np.where(np.sum(v_mask, axis=0) > deskewed_ink.shape[0] * 0.25)[0]

    y_lines = _cluster_1d(y_candidates)
    x_lines = _cluster_1d(x_candidates)

    num_rows = max(0, len(y_lines) - 1)
    num_cols = max(0, len(x_lines) - 1)

    cells: List[Dict[str, int]] = []
    for r in range(num_rows):
        for c in range(num_cols):
            cells.append({"row": r, "col": c, "rowspan": 1, "colspan": 1})
    return y_lines, x_lines, cells
