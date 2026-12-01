"""Extract one curved row from a photographed label using marked bounds."""

from collections.abc import Sequence

import cv2
import numpy as np


def rectify_line(image: np.ndarray, bands: Sequence[Sequence[float]], *,
                 nearest: bool = False) -> tuple[np.ndarray, dict]:
    """Resample a line with per-column upper/lower limits in input pixels.

    Bounds must use increasing x positions and sit inside the input image.
    The returned map describes where each result column samples the source.
    """
    points = np.asarray(bands, dtype=np.float32)
    height, width = image.shape[:2]
    if points.ndim != 2 or points.shape[1] != 3 or len(points) < 2:
        raise ValueError("Expected at least two (x, top, bottom) bounds")
    x, top, bottom = points.T
    if (not np.isfinite(points).all() or np.any(np.diff(x) <= 0)
            or np.any(top >= bottom) or x[0] < 0 or x[-1] >= width
            or top.min() < 0 or bottom.max() >= height):
        raise ValueError("Curved line bounds must be ordered and inside the source")
    step, rows = (1, 60) if nearest else (0.5, 96)
    source_x = np.arange(x[0], x[-1], step, dtype=np.float32)
    top_y = np.interp(source_x, x, top)
    bottom_y = np.interp(source_x, x, bottom)
    if nearest:
        y = np.rint(top_y + np.linspace(0, 1, rows)[:, None] * (bottom_y - top_y)).astype(int)
        flat = image[y, np.rint(source_x).astype(int)]
    else:
        row_fraction = np.linspace(0, 1, rows, dtype=np.float32)[:, None]
        flat = cv2.remap(image, np.broadcast_to(source_x, (rows, len(source_x))).copy(),
                         (top_y + row_fraction * (bottom_y - top_y)).astype(np.float32), cv2.INTER_CUBIC)
    mapping = {"source_bounds_xy": points.tolist(), "x_step_px": step,
               "interpolation": "nearest" if nearest else "bicubic", "output_wh": [flat.shape[1], flat.shape[0]]}
    return flat, mapping
