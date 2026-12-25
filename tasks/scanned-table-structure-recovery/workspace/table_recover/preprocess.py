from __future__ import annotations

import numpy as np
from scipy.ndimage import rotate


def binarize_scan(gray: np.ndarray) -> np.ndarray:
    """Buggy global threshold: fails under uneven scanner illumination."""
    return (gray < 175.0).astype(np.uint8)


def estimate_correction_angle(binary_ink: np.ndarray) -> float:
    best_angle = 0.0
    best_score = -1.0
    for angle in np.linspace(-6.0, 6.0, 49):
        rot = rotate(binary_ink.astype(float), float(angle), reshape=False, order=0)
        row_proj = np.sum(rot, axis=1)
        score = float(np.var(row_proj))
        if score > best_score:
            best_score = score
            best_angle = float(angle)
    return best_angle


def deskew_binary(binary_ink: np.ndarray, correction_deg: float) -> np.ndarray:
    """Buggy: rotates by -correction_deg instead of +correction_deg!"""
    rot = rotate(binary_ink.astype(float), -correction_deg, reshape=False, order=1)
    return (rot > 0.4).astype(np.uint8)
