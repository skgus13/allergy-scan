"""Reread padded windows along the long edge of a detected text line."""

from dataclasses import dataclass
from math import ceil, floor
from statistics import median

import cv2
import numpy as np

from .preprocessing import PreparedImage

Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class LineStrip:
    width: int
    height: int
    to_original: np.ndarray
    center_start: np.ndarray
    center_end: np.ndarray

    def distance_to(self, point: tuple[float, float]) -> float:
        segment = self.center_end - self.center_start
        delta = np.array(point) - self.center_start
        length_squared = np.dot(segment, segment)
        position = np.clip(np.dot(delta, segment) / length_squared, 0, 1) if length_squared else 0
        return float(np.linalg.norm(delta - position * segment))


@dataclass(frozen=True)
class RetryWindow:
    strip_box: Box
    source_box: Box
    source_polygon: list[list[float]]


def line_strip(item: dict) -> LineStrip:
    """Order a quadrilateral so its first edge follows the text line."""
    left, top, right, bottom = item["bbox"]
    rectangle = np.float32([[left, top], [right, top], [right, bottom], [left, bottom]])
    points = np.asarray(item.get("polygon", rectangle), dtype=np.float32)
    quad = cv2.convexHull(points).reshape(-1, 2) if points.shape == (4, 2) and np.isfinite(points).all() else rectangle
    if quad.shape != (4, 2) or abs(cv2.contourArea(quad)) < 1:
        quad = rectangle
    sides = np.linalg.norm(np.roll(quad, -1, axis=0) - quad, axis=1)
    if sides[1] + sides[3] > sides[0] + sides[2]:
        quad = np.roll(quad, -1, axis=0)
        sides = np.roll(sides, -1)
    direction = quad[1] - quad[0]
    if direction[np.argmax(np.abs(direction))] < 0:
        quad = np.roll(quad, -2, axis=0)

    width = max(2, round(float((sides[0] + sides[2]) / 2)) + 1)
    height = max(2, round(float((sides[1] + sides[3]) / 2)) + 1)
    strip = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    return LineStrip(width, height, cv2.getPerspectiveTransform(strip, quad),
                     (quad[0] + quad[3]) / 2, (quad[1] + quad[2]) / 2)


def make_retry_window(strip: LineStrip, box: Box, region: Box) -> RetryWindow | None:
    x0, y0, x1, y1 = box
    corners = np.float32([[x0, y0], [x1 - 1, y0], [x1 - 1, y1 - 1], [x0, y1 - 1]])
    denominators = corners @ strip.to_original[2, :2] + strip.to_original[2, 2]
    if x1 <= x0 or y1 <= y0 or (denominators <= 0).any():
        return None
    projected = cv2.perspectiveTransform(corners[None, :, :], strip.to_original)[0]
    low_x, low_y = projected.min(axis=0)
    high_x, high_y = projected.max(axis=0)
    bounds = (max(region[0], floor(low_x)), max(region[1], floor(low_y)),
              min(region[2], ceil(high_x) + 1), min(region[3], ceil(high_y) + 1))
    if bounds[2] > bounds[0] and bounds[3] > bounds[1]:
        return RetryWindow(box, bounds, projected.round(3).tolist())
    return None


def padded_windows(strip: LineStrip, region: Box) -> list[RetryWindow]:
    """Slide overlapping windows along the rectified line coordinates."""
    dx = max(2, round(0.40 * strip.height))
    dy = max(2, round(0.18 * strip.height))
    padded_width = strip.width + 2 * dx
    win = min(padded_width, max(100, 6 * strip.height))
    count = ceil((padded_width - win) / (0.65 * win)) + 1
    starts = np.rint(np.linspace(-dx, strip.width + dx - win, count)).astype(int).tolist()
    windows = []
    for start in starts:
        if window := make_retry_window(strip, (start, -dy, start + win, strip.height + dy), region):
            windows.append(window)
    return windows


def overlaps(a: Box, b: Box) -> bool:
    """Check whether two crops share positive image area."""
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def retry_input_size(width: int, height: int, scale: float) -> tuple[int, int]:
    """Use the same input limit for line windows and redetection crops."""
    factor = min(scale, 3200 / max(width, height))
    return max(1, round(width * factor)), max(1, round(height * factor))


def missing_row_bands(items: list[dict], region: Box) -> list[dict]:
    """Find an abnormal vertical gap between nearby rows in the same column."""
    rows = sorted(items, key=lambda row: sum(row["bbox"][1::2]))
    pairs = []
    for upper, lower in zip(rows, rows[1:]):
        x0, y0, x1, y1 = upper["bbox"]
        lx0, ly0, lx1, ly1 = lower["bbox"]
        shared = min(x1, lx1) - max(x0, lx0)
        smaller_width = min(x1 - x0, lx1 - lx0)
        up, down = (y0 + y1) / 2, (ly0 + ly1) / 2
        if smaller_width > 0 and shared >= 0.55 * smaller_width and down - up >= 0.5 * min(y1-y0, ly1-ly0):
            pairs.append((upper["id"], lower["id"], up, down))
    if len(pairs) < 3:
        return []
    spacing = median(down - up for _, _, up, down in pairs)
    return [{"between_line_ids": [above, below],
             "center_y_range": [up + 0.50 * spacing, down - 0.50 * spacing],
             "bbox": [region[0], max(region[1], ceil(up + 0.35 * spacing)),
                      region[2], min(region[3], round(down))]}
            for above, below, up, down in pairs if 1.6 * spacing <= down - up <= 3.0 * spacing]


def exclusion_shapes(items: list[dict], excluded: tuple[Box, ...]) -> list[list[list[int]]]:
    """Use a single matching detected label's outline when it fills the exclusion box."""
    outlines = []
    for x0, y0, x1, y1 in excluded:
        close = []
        for item in items:
            left, top, right, bottom = item["bbox"]
            if not x0 <= (left + right)/2 < x1 or not y0 <= (top + bottom)/2 < y1:
                continue
            shared_w = min(right, x1) - max(left, x0)
            shared_h = min(bottom, y1) - max(top, y0)
            polygon = item.get("polygon")
            if polygon and shared_w >= 0.75 * (x1 - x0) and shared_h >= 0.75 * (y1 - y0):
                close.append(polygon)
        outlines.append(close[0] if len(close) == 1 else [[x0, y0], [x1-1, y0], [x1-1, y1-1], [x0, y1-1]])
    return outlines


def prepare_probe(image: np.ndarray, box: Box, excluded_shapes: list[list[list[int]]],
                  *, scale: float = 2.0) -> PreparedImage:
    """Enlarge a redetection crop, masking protected pixels inside it."""
    left, top, right, bottom = box
    crop = image[top:bottom, left:right].copy()
    for outline in excluded_shapes:
        polygon = np.asarray(outline, dtype=np.int32) - np.int32([left, top])
        cv2.fillConvexPoly(crop, polygon, (255, 255, 255))
    width, height = right - left, bottom - top
    size = retry_input_size(width, height, scale)
    sx, sy = width / size[0], height / size[1]
    inverse = np.array([[sx, 0, left + (sx - 1) / 2], [0, sy, top + (sy - 1) / 2], [0, 0, 1]])
    pixels = cv2.resize(crop, size, interpolation=cv2.INTER_CUBIC if size[0] >= width else cv2.INTER_AREA)
    return PreparedImage(pixels, image.shape[1], image.shape[0], inverse,
                         {"window_bbox_original": list(box), "resized_to": list(size)})


def internal_window_edges(item: dict, window: RetryWindow, strip: LineStrip) -> tuple[bool, bool]:
    """Flag OCR lines touching an interior cut through the original line."""
    left, top, right, bottom = item["bbox"]
    quad = np.float32(item.get("polygon", [[left, top], [right, top], [right, bottom], [left, bottom]]))
    local = cv2.perspectiveTransform(quad[None, :, :], np.linalg.inv(strip.to_original))[0]
    cut_left, _, cut_right, _ = window.strip_box
    margin = max(2, 0.25 * strip.height)
    return (cut_left > 0 and local[:, 0].min() <= cut_left + margin,
            cut_right < strip.width and local[:, 0].max() >= cut_right - margin)


def prepare_window(image: np.ndarray, window: RetryWindow, strip: LineStrip, region: Box,
                   *, scale: float = 2.0) -> PreparedImage:
    """Enlarge only this window using the inverse map to original pixels."""
    x0, y0, x1, y1 = window.strip_box
    width, height = x1 - x0, y1 - y0
    size = retry_input_size(width, height, scale)
    sx, sy = width / size[0], height / size[1]
    inverse = strip.to_original @ np.array(
        [[sx, 0, x0 + (sx - 1) / 2], [0, sy, y0 + (sy - 1) / 2], [0, 0, 1]]
    )
    # Limit input pixels to the validated ingredient region.
    left, top, right, bottom = region
    roi_offset = np.array([[1, 0, -left], [0, 1, -top], [0, 0, 1]])
    pixels = cv2.warpPerspective(image[top:bottom, left:right], roi_offset @ inverse, size,
                                 flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    return PreparedImage(
        image_bgr=pixels, original_width=image.shape[1], original_height=image.shape[0],
        work_to_original=inverse,
        preprocessing={"window_bbox_original": list(window.source_box), "resized_to": list(size)},
    )
