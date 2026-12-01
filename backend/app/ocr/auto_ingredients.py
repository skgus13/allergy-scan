"""Run automatic ingredient-region selection and focused OCR on one photograph."""

from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from math import floor
from pathlib import Path
import re
import sqlite3

import cv2
import numpy as np

from .analysis_output import IngredientTextNotFound, build_analysis_response, load_retry_packet
from .bbox_retry import line_strip, make_retry_window, prepare_probe, prepare_window
from .curved_line import rectify_line
from .focused_retry import DEFAULT_FOCUSED_CALLS, reread_focused_ingredients
from .ingredient_correction import IngredientVocabulary, correct_ingredient_ocr
from .ingredient_scope import locate_ingredient_scope
from .label_retry import retry_unread_regions
from .preprocessing import InvalidImageError, PreparedImage, _decode_image
from .progressive_retry import RETRY_SCALES
from .recognition import OcrEngineError, REVIEW_THRESHOLD, recognize_image, recognize_positioned_row
from .section_parse import direct_contains_names, extract_facility_statement, extract_may_contain_statement


def _dark_notice_bounds(image: np.ndarray, box: tuple[int, int, int, int]) -> list[list[int]]:
    """Trace the edges of a wide dark band inside an OCR notice box."""
    x0, y0, x1, y1 = box
    height = y1 - y0
    if height < 8 or x1 - x0 < 2 * height:
        return []
    left = max(0, x0 - round(0.15 * height))
    right = min(image.shape[1], x1 + round(0.15 * height))
    top = max(0, y0 - round(0.05 * height))
    bottom = min(image.shape[0], y1 + round(0.16 * height))
    luminance = image[top:bottom, left:right].max(axis=2)
    dark = (luminance <= 0.53 * np.percentile(luminance, 85)).astype(np.uint8)
    kernel = np.ones((1, max(3, round(0.25 * height))), dtype=np.uint8)
    closed = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, kernel)
    _, labels, statistics, _ = cv2.connectedComponentsWithStats(closed)
    if len(statistics) < 2:
        return []
    component = 1 + int(np.argmax(statistics[1:, cv2.CC_STAT_AREA]))
    if statistics[component, cv2.CC_STAT_WIDTH] < 0.65 * (right - left):
        return []
    step = max(4, round(0.33 * height))
    radius = max(1, round(0.08 * height))
    bounds = []
    for x in range(x0 + step, x1 + 1, step):
        ys, _ = np.where(labels[:, max(0, x - left - radius):x - left + radius + 1] == component)
        if len(ys) < 2 * height:
            continue
        low, high = np.percentile(ys, (2, 98))
        if 0.42 * height <= high - low <= 1.15 * height:
            bounds.append([x, max(0, round(low + top) - 2), min(image.shape[0] - 1, round(high + top) + 1)])
    if len(bounds) < 3 or bounds[-1][0] - bounds[0][0] < 0.45 * (x1 - x0):
        return []
    if x0 < bounds[0][0]:
        bounds.insert(0, [x0, *bounds[0][1:]])
    if bounds[-1][0] < right - 1:
        bounds.append([right - 1, *bounds[-1][1:]])
    return bounds


def _read_direct_notice(image_bytes: bytes, ocr: dict, notice: dict | None) -> list[dict]:
    if not notice or notice["status"] == "ocr_text":
        return []
    image = _decode_image(image_bytes)
    frame = (0, 0, ocr["image_width"], ocr["image_height"])
    ids = notice["source_line_ids"]
    source = next(item for item in ocr["items"] if item["id"] == ids[0]) if len(ids) == 1 else notice
    strip = line_strip(source)
    margin = max(2, round(0.10 * strip.height))
    window = make_retry_window(strip, (-margin, -margin, strip.width + margin, strip.height + margin), frame)
    if window is None:
        return []
    attempts = []
    matched = defaultdict(dict)
    tentative = defaultdict(list)

    def record(crop, mode, scale, bands=None, bbox=None):
        result = recognize_positioned_row(crop)
        names = tuple(direct_contains_names(result["text"]))
        attempt = {"scale": scale, "mode": mode, "text": result["text"], "confidence": result["confidence"],
                   "names": list(names), "crop_bbox": bbox or window.source_box}
        if bands:
            attempt["automatic_band_bounds"] = bands
        attempts.append(attempt)
        if names and mode == "rectangular":
            tentative[names].append((attempt, result["character_centers"], crop.image_bgr.shape[1]))
        if names and result["confidence"] >= REVIEW_THRESHOLD:
            old = matched[names].get(scale)
            if not old or result["confidence"] > old["confidence"]:
                matched[names][scale] = attempt

    for mode in ("color", "inverted_gray"):
        for scale in RETRY_SCALES:
            crop = prepare_window(image, window, strip, frame, scale=scale)
            if mode == "inverted_gray":
                gray = cv2.cvtColor(crop.image_bgr, cv2.COLOR_BGR2GRAY)
                pixels = cv2.cvtColor(255 - gray, cv2.COLOR_GRAY2BGR)
                crop = PreparedImage(pixels, crop.original_width, crop.original_height,
                                     crop.work_to_original, crop.preprocessing)
            record(crop, mode, scale)
    if not any(len(reads) >= 2 for reads in matched.values()):
        left, top, right, bottom = notice["bbox"]
        height = bottom - top
        # A slightly lower, axis-aligned view can retain the lettering missed by a skewed detector box.
        for inset in (0.0, 0.08, 0.16):
            box = (max(0, left - round(0.12 * height)), top + round(inset * height),
                   min(frame[2], right + round(0.04 * height)), min(frame[3], bottom + round(0.06 * height)))
            for scale in RETRY_SCALES:
                record(prepare_probe(image, box, [], scale=scale), "rectangular", scale, bbox=box)
            if any(len(reads) >= 2 for reads in matched.values()):
                break
    if not any(len(reads) >= 2 for reads in matched.values()):
        contenders = [reads for reads in tentative.values() if len({item[0]["scale"] for item in reads}) >= 2]
        if len(contenders) == 1:
            best, centers, crop_width = max(contenders[0], key=lambda item: item[0]["confidence"])
            suffix = re.search(r"함\s*유[.。]?\s*$", best["text"])
            if suffix and len(centers) == len(best["text"]):
                left, top, right, bottom = best["crop_bbox"]
                start, end = centers[suffix.start()], centers[best["text"].rfind("유")]
                unit = (right - left) / crop_width
                pad = 0.42 * (end - start)
                box = (max(left, floor(left + (start - pad) * unit)), top,
                       min(right, floor(left + (end + pad) * unit) + 1), bottom)
                confirmations = []
                if box[2] > box[0]:
                    for scale in RETRY_SCALES:
                        crop = prepare_probe(image, box, [], scale=scale)
                        reading = recognize_positioned_row(crop)
                        attempts.append({"scale": scale, "mode": "suffix_confirmation", "text": reading["text"],
                                         "confidence": reading["confidence"], "names": [], "crop_bbox": box})
                        if "".join(reading["text"].split()) == "함유" and reading["confidence"] >= REVIEW_THRESHOLD:
                            confirmations.append(reading["confidence"])
                if len(confirmations) >= 2:
                    notice.update(text=best["text"], status="ocr_text", confidence=best["confidence"],
                                  method="repeated_notice_with_confirmed_suffix")
                    return attempts
    if not any(len(reads) >= 2 for reads in matched.values()):
        bands = _dark_notice_bounds(image, notice["bbox"])
        if bands:
            flat, _ = rectify_line(image, bands)
            gray = cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)
            for mode, variant in (("band_rectified", flat),
                                  ("band_rectified_inverted", cv2.cvtColor(255 - gray, cv2.COLOR_GRAY2BGR))):
                for scale in RETRY_SCALES:
                    pixels = cv2.resize(variant, (round(variant.shape[1] * scale / 2), round(48 * scale)),
                                        interpolation=cv2.INTER_CUBIC)
                    normalized = PreparedImage(pixels, image.shape[1], image.shape[0], np.eye(3), {})
                    record(normalized, mode, scale, bands)
    agreed = [list(reads.values()) for reads in matched.values() if len(reads) >= 2]
    if len(agreed) == 1:
        best = max(agreed[0], key=lambda attempt: attempt["confidence"])
        notice.update(text=best["text"], status="ocr_text", confidence=best["confidence"],
                      method="repeated_direct_notice_ocr")
    return attempts


def run_auto_ingredient_ocr(image_bytes: bytes, vocabulary: IngredientVocabulary, *,
                            initial_ocr: dict | None = None, label_retry: dict | None = None,
                            max_focused_calls: int = DEFAULT_FOCUSED_CALLS) -> dict:
    """Locate and read a label with no caller-supplied ingredient or word coordinates."""
    ocr = initial_ocr if initial_ocr is not None else recognize_image(image_bytes)
    if ocr["input_sha256"] != sha256(image_bytes).hexdigest():
        raise ValueError("The first-pass OCR belongs to a different image")
    if ocr["coordinate_space"] != "exif_transposed_original":
        raise ValueError("Automatic crops require original-image OCR coordinates")
    scope = locate_ingredient_scope(ocr, vocabulary)
    if not scope:
        return {"ocr": ocr, "scope": None}
    notice = scope["direct_contains"]
    original_notice = dict(notice) if notice else None
    direct_attempts = _read_direct_notice(image_bytes, ocr, notice)
    excluded = (tuple(notice["bbox"]),) if notice else ()
    result = correct_ingredient_ocr(
        ocr, vocabulary, tuple(scope["ingredient_region_bbox"]), exclude_regions=excluded,
        source_line_ids=set(scope["ingredient_line_ids"]),
    )
    source_lines = result["ingredient_postprocessing"]["corrected_ingredient_lines"]
    facility = extract_facility_statement(ocr["text"]) or extract_may_contain_statement(ocr["text"])
    result.update(
        scope=scope,
        original_direct_contains=original_notice,
        direct_contains_retry=direct_attempts,
        sections={
            "ingredients": {"text": "\n".join(line["text"] for line in source_lines),
                            "source_line_ids": [line["id"] for line in source_lines]},
            "direct_contains": notice or {"text": "", "status": "outside_visible_scope"},
            "cross_contact": facility or {"text": ""},
        },
    )
    result["label_retry"] = label_retry if label_retry is not None else retry_unread_regions(image_bytes, ocr)
    result["focused_retry"] = reread_focused_ingredients(image_bytes, result, vocabulary, max_calls=max_focused_calls)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--vocabulary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="Final analyze response JSON")
    parser.add_argument("--evidence-output", type=Path, help="Optional automatic region and OCR evidence JSON")
    parser.add_argument("--initial-ocr", type=Path, help="Reuse full-photo OCR for these exact image bytes")
    parser.add_argument("--label-retry", type=Path, help="Optional saved full-photo sliding evidence")
    parser.add_argument("--request-id")
    parser.add_argument("--max-focused-calls", type=int, default=DEFAULT_FOCUSED_CALLS)
    args = parser.parse_args()
    try:
        paths = [args.output] + ([args.evidence_output] if args.evidence_output else [])
        if len(set(path.resolve() for path in paths)) != len(paths) or any(path.exists() for path in paths):
            raise ValueError("Output paths must be new and distinct")
        data = args.image.read_bytes()
        initial = None
        if args.initial_ocr:
            saved = json.loads(args.initial_ocr.read_bytes())
            initial = saved.get("ocr", saved)
        if args.label_retry and initial is None:
            initial = recognize_image(data)
        retry = load_retry_packet(args.label_retry, "label_retry", initial) if args.label_retry else None
        decisions = []
        with IngredientVocabulary(args.vocabulary) as vocabulary:
            result = run_auto_ingredient_ocr(data, vocabulary, initial_ocr=initial, label_retry=retry,
                                             max_focused_calls=args.max_focused_calls)
            try:
                body = build_analysis_response(result, vocabulary, request_id=args.request_id,
                                               retry_evidence=decisions)
                status = 200
            except IngredientTextNotFound as error:
                body, status = error.as_response(), error.status_code
        entries = [(args.output, body)]
        if args.evidence_output:
            entries.append((args.evidence_output, {**result, "retry_decisions": decisions, "httpStatus": status}))
        encoded = [(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n") for path, value in entries]
        for path, content in encoded:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(content)
    except (OSError, ValueError, InvalidImageError, OcrEngineError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Automatic ingredient OCR failed: {error}\n")
    print(f"Saved HTTP {status} analysis response.")


if __name__ == "__main__":
    main()
