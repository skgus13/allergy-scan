"""Reread local parts of a label using first-pass OCR in original coordinates."""

from __future__ import annotations

from hashlib import sha256
from itertools import chain, islice, zip_longest
from math import ceil, floor
from statistics import median

import cv2
import numpy as np

from .bbox_retry import Box, LineStrip, RetryWindow, internal_window_edges, line_strip, padded_windows, prepare_probe, prepare_window
from .preprocessing import InvalidImageError, PreparedImage, _decode_image, _validate_quad
from .progressive_retry import DEFAULT_RETRY_BUDGET, RETRY_SCALES, run_progressive
from .recognition import OcrEngineError, REVIEW_THRESHOLD, recognize_prepared, recognize_projected_row
from .row_recovery import projected_row_windows


def _center(box: Box) -> tuple[float, float]:
    x0, y0, x1, y1 = box
    return (x0 + x1) / 2, (y0 + y1) / 2


def _size(box: Box) -> tuple[int, int]:
    return box[2] - box[0], box[3] - box[1]


def _covered_by(box: Box, other: Box) -> bool:
    width, height = _size(box)
    shared_x = max(0, min(box[2], other[2]) - max(box[0], other[0]))
    shared_y = max(0, min(box[3], other[3]) - max(box[1], other[1]))
    return shared_x * shared_y >= 0.85 * width * height


def _tile_edges(start: int, end: int, size: int) -> list[tuple[int, int]]:
    """Cover a long span with overlapping tiles of at most the requested size."""
    size = min(size, end - start)
    count = ceil((end - start - size) / (0.65 * size)) + 1
    return [(int(x), int(x) + size) for x in np.rint(np.linspace(start, end - size, count))]


def _gap_windows(rows: list[dict], region: Box):
    """Find wider gaps in columns with a measurable row spacing."""
    anchors = sorted((row for row in rows if sum(char.isalnum() for char in row["text"]) >= 3),
                     key=lambda row: _center(row["bbox"])[1])
    if len(anchors) < 4:
        return
    height = median(_size(row["bbox"])[1] for row in anchors)

    def same_column(a: Box, b: Box) -> bool:
        shared = min(a[2], b[2]) - max(a[0], b[0])
        return shared >= 0.55 * min(_size(a)[0], _size(b)[0]) and abs(a[0] - b[0]) <= 1.5 * height

    pairs = []
    for index, top in enumerate(anchors):
        up = _center(top["bbox"])[1]
        for bottom in anchors[index + 1:]:
            down = _center(bottom["bbox"])[1]
            if down - up >= 0.55 * height and same_column(top["bbox"], bottom["bbox"]):
                pairs.append((top, bottom, down - up))
                break
    if len(pairs) < 3:
        return
    spacing = median(pair[2] for pair in pairs)
    margin = max(2, round(height * 0.25))
    tile_height = min(800, round(4 * spacing))
    bands = []
    for top, bottom, distance in pairs:
        above, below = top["bbox"], bottom["bbox"]
        if distance < 1.6 * spacing or below[1] - above[3] < 0.25 * spacing:
            continue
        nearby = [above, below] + [
            row["bbox"] for row in anchors
            if same_column(above, row["bbox"])
            and any(abs(_center(row["bbox"])[1] - _center(box)[1]) <= 3 * spacing for box in (above, below))
        ]
        x0 = max(region[0], min(box[0] for box in nearby) - margin)
        x1 = min(region[2], max(box[2] for box in nearby) + margin)
        y0, y1 = max(region[1], above[3] - margin), min(region[3], below[1] + margin)
        bands.append(((x0, y0, x1, y1), [top["id"], bottom["id"]], [above[3], below[1]]))

    # Short side notes can bracket the same missing area as the main column.
    # Prefer the wider band when it covers most of the smaller one.
    distinct = []
    for band in sorted(bands, key=lambda entry: _size(entry[0])[0] * _size(entry[0])[1], reverse=True):
        if not any(_covered_by(band[0], other[0]) for other in distinct):
            distinct.append(band)
    for (x0, y0, x1, y1), between, gap in sorted(distinct, key=lambda entry: entry[0][1]):
        for top_y, bottom_y in _tile_edges(y0, y1, tile_height):
            for left, right in _tile_edges(x0, x1, 800):
                box = (left, top_y, right, bottom_y)
                yield {"strategy": "missing_band", "crop_bbox": box, "native_size": _size(box),
                       "between_line_ids": between, "gap_y_range": gap}


def _line_windows(rows: list[dict], strips: dict[str, LineStrip], region: Box):
    for row in sorted(rows, key=lambda item: item["confidence"]):
        if row["confidence"] >= REVIEW_THRESHOLD and not row.get("needs_review", False):
            continue
        for crop in padded_windows(strips[row["id"]], region):
            yield {"strategy": "line_window", "source_line_id": row["id"],
                   "crop_bbox": crop.source_box, "crop_polygon": crop.source_polygon,
                   "window_in_rectified_line": crop.strip_box, "native_size": _size(crop.strip_box)}


def retry_unread_regions(image_bytes: bytes, ocr: dict, *, max_windows: int = DEFAULT_RETRY_BUDGET) -> dict:
    """Return local OCR candidates for uncertain rows and likely missing text bands."""
    if max_windows < 1:
        raise ValueError("Retry window budget must be positive")
    digest = sha256(image_bytes).hexdigest()
    if digest != ocr["input_sha256"] or ocr["coordinate_space"] != "exif_transposed_original":
        raise InvalidImageError("Label retry requires the original image and its original-coordinate OCR result")
    width, height = ocr["image_width"], ocr["image_height"]
    image = _decode_image(image_bytes)
    if image.shape[1::-1] != (width, height):
        raise InvalidImageError("Retry image dimensions differ from the original OCR canvas")
    region = (0, 0, width, height)
    selected_quad = ocr.get("preprocessing", {}).get("region_quad")
    quad = _validate_quad(selected_quad, width, height) if selected_quad is not None else None
    if quad is not None:
        left, top = quad.min(axis=0)
        right, bottom = quad.max(axis=0)
        region = (floor(left), floor(top), ceil(right) + 1, ceil(bottom) + 1)
        mask = np.zeros((height, width), dtype=np.uint8)
        cv2.fillConvexPoly(mask, np.rint(quad).astype(np.int32), 255)
        image[mask == 0] = 255

    def inside_scope(box: Box) -> bool:
        return quad is None or cv2.pointPolygonTest(quad, _center(box), False) >= 0

    rows = [row for row in ocr["items"] if min(_size(row["bbox"])) > 0 and inside_scope(row["bbox"])]
    strips = {row["id"]: line_strip(row) for row in rows}
    gap_and_line = zip_longest(_gap_windows(rows, region), _line_windows(rows, strips, region))
    planned = (window for pair in gap_and_line for window in pair if window is not None)
    if not rows and quad is not None:
        planned = ({"strategy": "selected_region", "crop_bbox": (x0, y0, x1, y1),
                    "native_size": (x1 - x0, y1 - y0)}
                   for y0, y1 in _tile_edges(region[1], region[3], 800)
                   for x0, x1 in _tile_edges(region[0], region[2], 800))
    # Give each planned crop room to run all scales even when the label has many lines.
    slots = max(1, max_windows // len(RETRY_SCALES))
    projected = islice(projected_row_windows(image, rows, strips, region), max(1, slots // 2))
    windows = list(islice(chain(projected, planned), slots))

    def line_crop(window: dict) -> RetryWindow:
        return RetryWindow(window["window_in_rectified_line"], window["crop_bbox"], window["crop_polygon"])

    def prepare(window: dict, scale: float) -> PreparedImage:
        if window.get("recovery_method") == "projected_row":
            strip = line_strip({"bbox": window["crop_bbox"], "polygon": window["crop_polygon"]})
            crop = RetryWindow((0, 0, strip.width, strip.height), window["crop_bbox"], window["crop_polygon"])
            prepared = prepare_window(image, crop, strip, region, scale=scale)
            prepared.preprocessing["projected_row"] = True
            return prepared
        if window["strategy"] == "line_window":
            return prepare_window(image, line_crop(window), strips[window["source_line_id"]], region, scale=scale)
        return prepare_probe(image, window["crop_bbox"], [], scale=scale)

    def inspect(window: dict, reread: dict, attempt_id: str) -> tuple[dict, list[dict]]:
        kept, complete, clipped_ids = [], [], []
        strip = strips.get(window.get("source_line_id"))
        for row in reread["items"]:
            box = row["bbox"]
            cx, cy = _center(box)
            crop_x0, crop_y0, crop_x1, crop_y1 = window["crop_bbox"]
            if min(_size(box)) <= 0 or not inside_scope(box) or not (crop_x0 <= cx < crop_x1 and crop_y0 <= cy < crop_y1):
                continue
            if window.get("recovery_method") == "projected_row" and reread.get("reader") != "detector_fallback":
                clipped = any(not (region[0] <= x < region[2] and region[1] <= y < region[3])
                              for x, y in window["crop_polygon"])
            elif strip is not None:
                distance = strip.distance_to((cx, cy))
                if distance > 0.65 * strip.height or any(other.distance_to((cx, cy)) < distance for other in strips.values()):
                    continue
                clipped = any(internal_window_edges(row, line_crop(window), strip))
            else:
                gap = window.get("gap_y_range")
                if gap is not None and not gap[0] <= cy < gap[1]:
                    continue
                clipped = ((crop_x0 > region[0] and box[0] <= crop_x0) or
                           (crop_x1 < region[2] and box[2] >= crop_x1 - 1) or
                           (crop_y0 > region[1] and box[1] <= crop_y0) or
                           (crop_y1 < region[3] and box[3] >= crop_y1 - 1))
            aligned = {**row, "id": f"{attempt_id}_{row['id']}"}
            kept.append(aligned)
            if clipped:
                clipped_ids.append(aligned["id"])
            else:
                complete.append(aligned)
        evidence = {"ocr_items": reread["items"], "aligned_items": kept, "clipped_item_ids": clipped_ids}
        if "reader" in reread:
            evidence["reader"] = reread["reader"]
        return evidence, complete

    def read(prepared: PreparedImage) -> dict:
        if prepared.preprocessing.get("projected_row"):
            try:
                return {**recognize_projected_row(prepared, digest), "reader": "direct_recognition"}
            except OcrEngineError:
                return {**recognize_prepared(prepared, digest), "reader": "detector_fallback"}
        return recognize_prepared(prepared, digest)

    attempts, summaries = run_progressive(
        windows, prepare=prepare, read=read,
        inspect=inspect, max_calls=max_windows,
    )
    return {"coordinate_space": ocr["coordinate_space"], "region_bbox": list(region),
            "window_budget": max_windows, "scales": list(RETRY_SCALES), "windows": summaries, "attempts": attempts}
