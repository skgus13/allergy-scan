"""Automatically crop and reread uncertain names inside detected ingredient rows."""

from __future__ import annotations

from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import sha256
from itertools import zip_longest
from math import ceil, floor
import re
from statistics import median

import cv2
import numpy as np

from .bbox_retry import LineStrip, RetryWindow, exclusion_shapes, line_strip, make_retry_window, prepare_window
from .ingredient_consensus import position_overlap, word_interval
from .ingredient_correction import IngredientVocabulary, syllable_parts
from .line_join import ingredient_name_spans, normalize_term, suggest_line_joins
from .preprocessing import PreparedImage, _decode_image
from .progressive_retry import RETRY_SCALES, run_progressive
from .recognition import REVIEW_THRESHOLD, recognize_positioned_row

DEFAULT_FOCUSED_CALLS = 108
_NON_NAME = re.compile(r"^(?:감미료|보존료|착색료|향미증진제|고형분|(?:국|외국|국내|수입|미국|중국|일본|"
                       r"호주|캐나다|인도|뉴질랜드|프랑스|독일|필리핀|말레이시아|인도네시아|태국|베트남)산)$")


def _rectified_interval(row: dict, span: tuple[int, int], strip: LineStrip) -> tuple[float, float]:
    pixels = float(np.linalg.norm(strip.center_end - strip.center_start))
    return tuple(value * (strip.width - 1) / max(1, pixels) for value in word_interval(row, span, strip))


def _localized_words(reading: dict, width: int):
    text = reading["text"]
    centers = reading["character_centers"]
    if len(centers) != len(text) or not centers:
        return []
    spans = []
    for word, start, end in ingredient_name_spans(text):
        advance = median(np.diff(centers[start:end])) if end - start >= 2 else width / max(1, len(text))
        pitch = max(1.0, float(advance))
        left = max(0.0, centers[start] - 0.50 * pitch)
        right = min(float(width), centers[end - 1] + 0.50 * pitch)
        spans.append((word, start, end, (left, right), pitch))
    return spans


def _estimate_word(raw: str, predicted: tuple[float, float], aligned: list):
    key = normalize_term(raw)
    candidates = []
    for word, _, _, interval, pitch in aligned:
        similarity = SequenceMatcher(None, key, normalize_term(word), autojunk=False).ratio()
        overlap = position_overlap(predicted, interval)
        if similarity >= 0.65 and overlap >= 0.38 and interval[1] - interval[0] <= 1.30 * (predicted[1] - predicted[0]):
            candidates.append((similarity + overlap, interval, pitch))
    if candidates:
        _, interval, pitch = max(candidates, key=lambda value: value[0])
        return interval, pitch, "ctc"
    pitch = (predicted[1] - predicted[0]) / max(1, len(key))
    return predicted, max(1.0, pitch), "character_advance"


def _plan_crop(strip: LineStrip, field, reading: dict, row: dict, region, alternate: bool) -> dict | None:
    text, start, end, reason = field
    predicted = _rectified_interval(row, (start, end), strip)
    aligned = _localized_words(reading, strip.width)
    (left, right), pitch, method = _estimate_word(text, predicted, aligned)
    edge = (0.22 if alternate else 0.30) * strip.height
    if start == 0:
        left = min(left, 0)
    if not row["text"][end:].strip():
        right = max(right, strip.width + edge)
    margin = (0.25 if alternate and method == "ctc" else 0.12) * pitch
    top = round((0.11 if method == "ctc" else 0.14) * strip.height) if alternate else 0
    bottom = round(0.94 * strip.height) if alternate and method == "ctc" else strip.height
    window = make_retry_window(strip, (floor(left - margin), top, ceil(right + margin), bottom), region)
    if window is None:
        return None
    x0, y0, x1, y1 = window.strip_box
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    # Narrow glyphs on a curved or oblique surface benefit from extra horizontal sampling.
    stretch = round(max(1.0, min(2.0, (0.64 if alternate else 0.56) * strip.height / pitch)), 2)
    if alternate and method == "character_advance":
        stretch = 1.0
    return {
        "strategy": "automatic_ingredient_word", "source_line_id": row["id"],
        "crop_bbox": window.source_box, "crop_polygon": window.source_polygon,
        "strip_crop": window.strip_box, "native_size": (x1 - x0, y1 - y0),
        "target_text": text, "target_char_span": [start, end], "reason": reason,
        "position_method": method, "horizontal_stretch": stretch, "alternate": alternate,
    }


def _extra_width(prepared: PreparedImage, stretch: float) -> PreparedImage:
    height, width = prepared.image_bgr.shape[:2]
    target = min(3200, round(width * stretch))
    if target <= width:
        return prepared
    pixels = cv2.resize(prepared.image_bgr, (target, height), interpolation=cv2.INTER_CUBIC)
    sx = width / target
    shift = np.array([[sx, 0, (sx - 1) / 2], [0, 1, 0], [0, 0, 1]])
    return PreparedImage(pixels, prepared.original_width, prepared.original_height,
                         prepared.work_to_original @ shift, prepared.preprocessing)


def _same_printed_name(key: str, target: str) -> bool:
    if key == target:
        return True
    if len(key) != len(target) or not re.fullmatch(r"[가-힣]+", key + target):
        return False
    return sum(a != b for left, right in zip(key, target, strict=True)
               for a, b in zip(syllable_parts(left), syllable_parts(right), strict=True)) <= 1


def _decoded_items(reading: dict, prepared: PreparedImage, attempt_id: str,
                   target_text: str, possible_row_wrap: bool) -> tuple[list[dict], list[str]]:
    height, width = prepared.image_bgr.shape[:2]
    text = reading["text"]
    items, clipped = [], []
    for word, start, end, (left, right), pitch in _localized_words(reading, width):
        if right <= left:
            continue
        points = np.float32([[left, 0], [right, 0], [right, height - 1], [left, height - 1]])
        quad = cv2.perspectiveTransform(points[None, :, :], prepared.work_to_original)[0]
        low_x, low_y = quad.min(axis=0)
        high_x, high_y = quad.max(axis=0)
        box = [max(0, floor(low_x)), max(0, floor(low_y)),
               min(prepared.original_width, ceil(high_x) + 1), min(prepared.original_height, ceil(high_y) + 1)]
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        identifier = f"{attempt_id}_term_{len(items) + 1:02}"
        items.append({"id": identifier, "text": word, "confidence": reading["confidence"],
                      "bbox": box, "polygon": quad.round(2).tolist()})
        # A decoded character at a crop edge may be part of a longer printed name.
        centers = reading["character_centers"]
        key, target = normalize_term(word), normalize_term(target_text)
        unsupported_fragment = (len(key) <= 2 and key != target) or (
            len(key) <= 3 and (not text[:start].strip() or not text[end:].strip())
            and SequenceMatcher(None, key, target, autojunk=False).ratio() < 0.60
        )
        unsupported_wrap = possible_row_wrap and not text[:start].strip() and not _same_printed_name(key, target)
        if (unsupported_fragment or unsupported_wrap or (not text[:start].strip() and centers[start] < 0.24 * pitch)
                or (not text[end:].strip() and width - centers[end - 1] < 0.24 * pitch)):
            clipped.append(identifier)
    return items, clipped


def reread_focused_ingredients(image_bytes: bytes, result: dict, vocabulary: IngredientVocabulary,
                               *, max_calls: int = DEFAULT_FOCUSED_CALLS) -> dict:
    """Plan from original OCR and dictionary matches, then reread local word windows."""
    if max_calls < len(RETRY_SCALES):
        raise ValueError("Focused retry needs room for the configured zoom levels")
    ocr = result["ocr"]
    digest = sha256(image_bytes).hexdigest()
    if digest != ocr["input_sha256"] or ocr["coordinate_space"] != "exif_transposed_original":
        raise ValueError("Focused retry requires the source image and original-image row coordinates")
    post = result.get("ingredient_postprocessing")
    base = {"coordinate_space": ocr["coordinate_space"], "input_sha256": digest,
            "alignment_reads": [], "target_count": 0, "windows": [], "attempts": []}
    if not post:
        return base
    region = tuple(post["ingredient_region_bbox"])
    exclusions = tuple(map(tuple, post["excluded_regions_bbox"]))
    image = _decode_image(image_bytes)
    if image.shape[1::-1] != (ocr["image_width"], ocr["image_height"]):
        raise ValueError("Focused retry image dimensions differ from the OCR canvas")
    masked = image.copy()
    for polygon in exclusion_shapes(ocr["items"], exclusions):
        cv2.fillConvexPoly(masked, np.asarray(polygon, dtype=np.int32), (255, 255, 255))
    source_ids = {row["id"] for row in post["corrected_ingredient_lines"]}
    source_rows = [row for row in ocr["items"] if row["id"] in source_ids]
    exact = lru_cache(maxsize=4096)(vocabulary.exact)
    wrapped_heads = {
        join["source_line_ids"][1] for join in suggest_line_joins(source_rows, region, keep_phrase=True)
        if exact(normalize_term(join["source_fragments"][0])) is None
    }
    fields_by_row = {}
    for row in source_rows:
        fields = []
        uncertain = row["confidence"] < REVIEW_THRESHOLD or row.get("needs_review", False)
        for text, start, end in ingredient_name_spans(row["text"]):
            name = normalize_term(text)
            if not re.search(r"[가-힣]", name) or _NON_NAME.fullmatch(name):
                continue
            known = exact(name) is not None
            if not known or uncertain:
                fields.append((text, start, end, "low_confidence" if known else "vocabulary_miss"))
        if fields:
            fields_by_row[row["id"]] = (row, sorted(fields, key=lambda field: field[3] == "low_confidence"))
    slots = max_calls // len(RETRY_SCALES)
    primary_limit = max(1, round(0.75 * slots))
    candidates = []
    for level in zip_longest(*(fields for _, fields in fields_by_row.values())):
        candidates.extend((line_id, field) for line_id, field in zip(fields_by_row, level) if field is not None)
    selected = candidates[:primary_limit]
    base["target_count"] = len(candidates)

    strips = {}
    for line_id in dict.fromkeys(line_id for line_id, _ in selected):
        row = fields_by_row[line_id][0]
        strip = strips[line_id] = line_strip(row)
        window = make_retry_window(strip, (0, 0, strip.width, strip.height), region)
        if window is None:
            continue
        prepared = prepare_window(masked, window, strip, region, scale=1.0)
        reading = recognize_positioned_row(prepared)
        factor = strip.width / prepared.image_bgr.shape[1]
        reading["character_centers"] = [center * factor for center in reading["character_centers"]]
        base["alignment_reads"].append({"line_id": line_id, **reading})
    alignment = {item["line_id"]: item for item in base["alignment_reads"]}
    empty = {"text": "", "character_centers": []}
    def plans(targets, alternate):
        boxes = []
        for line_id, field in targets:
            row = fields_by_row[line_id][0]
            plan = _plan_crop(strips[line_id], field, alignment.get(line_id, empty), row, region, alternate)
            if plan:
                plan["possible_row_wrap"] = line_id in wrapped_heads and field[1] == 0
                boxes.append(plan)
        return boxes

    rendered = None

    def prepare(spec, scale):
        nonlocal rendered
        window = RetryWindow(spec["strip_crop"], spec["crop_bbox"], spec["crop_polygon"])
        image_crop = prepare_window(masked, window, strips[spec["source_line_id"]], region, scale=scale)
        rendered = _extra_width(image_crop, spec["horizontal_stretch"])
        return rendered

    def inspect(spec, reread, attempt_id):
        items, cut = _decoded_items(reread, rendered, attempt_id, spec["target_text"], spec["possible_row_wrap"])
        complete = [item for item in items if item["id"] not in cut and exact(normalize_term(item["text"]))]
        return {"crop_ocr_text": reread["text"], "crop_ocr_confidence": reread["confidence"],
                "aligned_items": items, "clipped_item_ids": cut}, complete

    specs = plans(selected, False)
    attempts, windows = run_progressive(specs, prepare=prepare, read=recognize_positioned_row, inspect=inspect,
                                        max_calls=max_calls)
    remaining = max_calls - len(attempts)
    if remaining >= len(RETRY_SCALES) and not any("error" in attempt for attempt in attempts):
        closed = {(row["source_line_id"], tuple(row["target_char_span"])) for row in windows
                  if row["stop_reason"] == "consistent_reading"}
        strongest = {}
        for attempt in attempts:
            target = (attempt["source_line_id"], tuple(attempt["target_char_span"]))
            strongest[target] = max(strongest.get(target, 0), attempt.get("crop_ocr_confidence", 0))
        unfinished = [(line_id, field) for line_id, field in selected if (line_id, field[1:3]) not in closed]
        previous_words = {}
        packet = result.get("label_retry") or ocr.get("label_retry") or {}
        for attempt in packet.get("attempts", ()):
            needle = attempt.get("source_line_id")
            if needle in strips:
                for row in attempt.get("aligned_items", ()):
                    for word, start, end in ingredient_name_spans(row["text"]):
                        key = normalize_term(word)
                        if exact(key):
                            previous_words.setdefault(needle, []).append(
                                (key, word_interval(row, (start, end), strips[needle])),
                            )

        def priority(pair):
            line_id, field = pair
            text, start, end, _ = field
            key = normalize_term(text)
            box = word_interval(fields_by_row[line_id][0], (start, end), strips[line_id])
            support = 0.0
            for old_key, old_box in previous_words.get(line_id, ()):
                overlap = position_overlap(box, old_box)
                if overlap < 0.55:
                    continue
                comparison = SequenceMatcher(None, key, old_key, autojunk=False)
                if comparison.ratio() >= 0.55 or comparison.find_longest_match().size >= 3:
                    support = max(support, overlap)
            return support, strongest.get((line_id, (start, end)), 0)

        unfinished.sort(key=priority, reverse=True)
        retry_specs = plans(unfinished[:remaining // len(RETRY_SCALES)], True)
        more, alternatives = run_progressive(retry_specs, prepare=prepare, read=recognize_positioned_row,
                                             inspect=inspect, max_calls=remaining, id_prefix="alt_")
        attempts.extend(more)
        windows.extend(alternatives)
    return {**base, "attempts": attempts, "windows": windows}
