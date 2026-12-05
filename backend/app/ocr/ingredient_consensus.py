"""Combine ingredient names from overlapping, enlarged OCR readings."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
import re
from unicodedata import east_asian_width

import numpy as np

from .bbox_retry import Box, LineStrip, RetryWindow, internal_window_edges, line_strip
from .ingredient_correction import IngredientVocabulary, syllable_parts
from .line_join import ingredient_name_spans, is_other_label, normalize_term
from .recognition import REVIEW_THRESHOLD

_HANGUL_NAME = re.compile(r"[가-힣]{4,32}")
_HANGUL = re.compile(r"[가-힣]+")
Interval = tuple[float, float]


@dataclass(frozen=True)
class _Reading:
    text: str
    key: str
    interval: Interval
    scale: float
    zoom: float
    confidence: float
    attempt_id: str
    ocr_row_id: str

    @property
    def weight(self) -> float:
        return 1 + 0.12 * max(0, min(2, self.zoom - 2))


def word_interval(row: dict, span: tuple[int, int], strip: LineStrip) -> Interval:
    """Estimate a word's position along the original row from its character offsets."""
    x0, y0, x1, y1 = row["bbox"]
    polygon = np.asarray(row.get("polygon") or [[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    direction = strip.center_end - strip.center_start
    length = float(np.linalg.norm(direction))
    if not length:
        return (0.0, 0.0)
    projected = (polygon - strip.center_start) @ (direction / length)
    left, right = float(projected.min()), float(projected.max())
    advances = [1.0 if east_asian_width(char) in ("W", "F") else 0.55 if char.isalnum() else 0.35
                for char in row["text"]]
    width = sum(advances)
    if not width:
        return (left, left)
    start, end = span
    return (left + (right - left) * sum(advances[:start]) / width,
            left + (right - left) * sum(advances[:end]) / width)


def position_overlap(a: Interval, b: Interval) -> float:
    width = max(a[1] - a[0], b[1] - b[0])
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0])) / width if width > 0 else 0.0


def _contains(box: Box, x: float, y: float) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _similar_fragment(left: str, right: str) -> bool:
    if left == right:
        return True
    if not (_HANGUL.fullmatch(left) and _HANGUL.fullmatch(right)):
        return False
    return sum(a != b for x, y in zip(left, right, strict=True)
               for a, b in zip(syllable_parts(x), syllable_parts(y), strict=True)) == 1


def _part_of_longer_word(key: str, interval: Interval, open_left: bool, open_right: bool,
                         references: list[tuple[str, Interval]]) -> bool:
    width = interval[1] - interval[0]
    if width <= 0:
        return True
    for longer, reference in references:
        shared = min(reference[1], interval[1]) - max(reference[0], interval[0])
        if len(longer) <= len(key) or shared < 0.75 * width:
            continue
        if open_right and reference[1] > interval[1] and _similar_fragment(key, longer[:len(key)]):
            return True
        if open_left and reference[0] < interval[0] and _similar_fragment(key, longer[-len(key):]):
            return True
    return False


def _attempt_words(attempt: dict, strip: LineStrip, region: Box, excluded: tuple[Box, ...],
                   blocked_keys: set[str], references: list[tuple[str, Interval]], stage: str):
    scale = float(attempt["requested_scale"])
    zoom = round(min(attempt.get("effective_scale") or (scale, scale)), 2)
    direction = strip.center_end - strip.center_start
    length = float(np.linalg.norm(direction))
    if not length or not isfinite(zoom) or zoom <= 1:
        return
    unit = direction / length
    fragments: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for fragment in attempt.get("clipped_fragments") or ():
        for row_id, span in zip(fragment["source_line_ids"], fragment["source_char_spans"], strict=True):
            fragments[row_id].append(tuple(span))
    clipped_rows = set(attempt.get("clipped_item_ids") or ())
    window = (
        RetryWindow(attempt["window_in_rectified_line"], attempt["crop_bbox"], attempt["crop_polygon"])
        if attempt.get("window_in_rectified_line") and attempt.get("crop_polygon") else None
    )
    for row in attempt.get("aligned_items") or ():
        text, confidence = row["text"], row["confidence"]
        x0, y0, x1, y1 = row["bbox"]
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        if (not 0 < confidence <= 1 or is_other_label(text) or not _contains(region, x, y)
                or any(_contains(box, x, y) for box in excluded)
                or strip.distance_to((x, y)) > 0.65 * strip.height):
            continue
        cut_left, cut_right = internal_window_edges(row, window, strip) if window else (False, False)
        if row["id"] in clipped_rows and not (cut_left or cut_right):
            cut_left = cut_right = True
        for word, start, end in ingredient_name_spans(text):
            key = normalize_term(word)
            if not key or key in blocked_keys:
                continue
            open_left, open_right = not text[:start].strip(), not text[end:].strip()
            if (cut_left and open_left) or (cut_right and open_right):
                continue
            if any(start < stop and end > begin for begin, stop in fragments.get(row["id"], ())):
                continue
            interval = word_interval(row, (start, end), strip)
            word_x, word_y = strip.center_start + unit * ((interval[0] + interval[1]) / 2)
            if not _contains(region, word_x, word_y) or any(_contains(box, word_x, word_y) for box in excluded):
                continue
            if _part_of_longer_word(key, interval, open_left, open_right, references):
                continue
            yield _Reading(word, key, interval, scale, zoom, confidence, f"{stage}:{attempt['id']}", row["id"])


def _word_groups(readings: list[_Reading]) -> list[list[_Reading]]:
    groups: list[list[_Reading]] = []
    # Compare to a fixed anchor so drift between windows does not join adjacent words.
    for reading in sorted(readings, key=lambda item: item.confidence * item.weight, reverse=True):
        group = max(groups, key=lambda items: position_overlap(items[0].interval, reading.interval), default=None)
        if group and position_overlap(group[0].interval, reading.interval) >= 0.55:
            group.append(reading)
        else:
            groups.append([reading])
    return groups


def _observed_syllable_parts(name: str, readings: list[_Reading]) -> bool:
    return len({reading.key for reading in readings}) >= 2 and all(
        all(any(syllable_parts(reading.key[index])[piece] == value for reading in readings)
            for piece, value in enumerate(syllable_parts(char)))
        for index, char in enumerate(name)
    )


def _rank_words(group: list[_Reading], exact, alternatives) -> list[dict]:
    by_name: dict[str, dict[float, tuple[float, _Reading]]] = defaultdict(dict)
    for reading in group:
        key = reading.key
        if exact(key):
            candidates = ((key, 1.0),)
        elif _HANGUL_NAME.fullmatch(key):
            candidates = tuple((term["term_key"], 0.60) for term in alternatives(key)
                               if term["jamo_substitutions"] == 1)
        else:
            continue
        for candidate, similarity in candidates:
            weight = reading.confidence * reading.weight * similarity
            old = by_name[candidate].get(reading.scale)
            if old is None or weight > old[0]:
                by_name[candidate][reading.scale] = weight, reading

    ranked = []
    any_exact = any(exact(reading.key) for reading in group)
    for key, votes in by_name.items():
        by_zoom: dict[float, tuple[float, _Reading]] = {}
        for weight, reading in sorted(votes.values(), key=lambda vote: vote[0], reverse=True):
            by_zoom.setdefault(reading.zoom, (weight, reading))
        support = [reading for _, reading in by_zoom.values()]
        exact_count = sum(reading.key == key for reading in support)
        score = sum(weight for weight, _ in by_zoom.values())
        confidence = sum(reading.weight * reading.confidence for reading in support) / sum(
            reading.weight for reading in support
        )
        grounded = exact_count > 0 or (not any_exact and _observed_syllable_parts(key, support))
        ranked.append({
            "term_key": key,
            "display_name": exact(key)["display_name"],
            "score": round(score, 6),
            "confidence": round(confidence, 6),
            "exact_count": exact_count,
            "eligible": len(support) >= 2 and confidence >= REVIEW_THRESHOLD and grounded,
            "readings": [
                {"text": reading.text, "scale": reading.scale, "effective_scale": reading.zoom,
                 "confidence": reading.confidence, "attempt_id": reading.attempt_id,
                 "ocr_row_id": reading.ocr_row_id, "interval": [round(value, 2) for value in reading.interval]}
                for reading in sorted(support, key=lambda item: item.scale)
            ],
        })
    return sorted(ranked, key=lambda item: (-item["score"], item["term_key"]))


def resolve_retry_ingredients(
    lines: dict[str, dict], vocabulary: IngredientVocabulary, packets: dict[str, dict | None],
    region: Box, excluded: tuple[Box, ...], blocked: dict[str, list[tuple[int, int]]],
) -> list[dict]:
    """Return accepted names and review candidates with their original-row evidence."""
    if not any(packets.values()):
        return []
    strips = {line_id: line_strip(row) for line_id, row in lines.items()}
    exact = lru_cache(maxsize=4096)(vocabulary.exact)
    alternatives = lru_cache(maxsize=4096)(vocabulary.alternatives)
    references = {}
    blocked_keys: dict[str, set[str]] = defaultdict(set)
    for line_id, line in lines.items():
        references[line_id] = []
        for word, start, end in ingredient_name_spans(line["text"]):
            key = normalize_term(word)
            if any(start < stop and end > begin for begin, stop in blocked.get(line_id, ())):
                blocked_keys[line_id].add(key)
            if exact(key) or (_HANGUL_NAME.fullmatch(key) and any(
                term["jamo_substitutions"] == 1 for term in alternatives(key)
            )):
                references[line_id].append((key, word_interval(line, (start, end), strips[line_id])))
    by_line: dict[str, list[_Reading]] = defaultdict(list)
    for stage, packet in packets.items():
        for attempt in packet.get("attempts", ()) if packet else ():
            line_id = attempt.get("source_line_id")
            scale = attempt.get("requested_scale")
            if line_id not in strips or attempt.get("error") or not scale or not isfinite(scale) or scale <= 1:
                continue
            by_line[line_id].extend(_attempt_words(attempt, strips[line_id], region, excluded,
                                                  blocked_keys[line_id], references[line_id], stage))

    decisions = []
    for line_id, readings in by_line.items():
        for group in _word_groups(readings):
            if len({reading.scale for reading in group}) < 2:
                continue
            ranked = _rank_words(group, exact, alternatives)
            if not ranked:
                continue
            winner = ranked[0]
            distinct = len(ranked) == 1 or winner["score"] > 1.10 * ranked[1]["score"]
            decisions.append({
                "source_line_id": line_id,
                "interval": group[0].interval,
                "status": "accepted" if winner["eligible"] and distinct else "needs_confirmation",
                "candidates": ranked[:3],
            })
    return decisions
