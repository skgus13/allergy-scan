"""Build the Word spec's analysis response from reviewed ingredient OCR."""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Iterable, Mapping
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
from statistics import fmean
from uuid import uuid4

from .bbox_retry import line_strip
from .ingredient_consensus import position_overlap, resolve_retry_ingredients, word_interval
from .ingredient_correction import IngredientVocabulary, correct_ingredient_ocr
from .line_join import ingredient_name_spans, normalize_term, suggest_line_joins
from .recognition import REVIEW_THRESHOLD
from .section_parse import direct_contains_names

_VERDICTS = {"DANGER", "CAUTION", "SAFE", "UNCERTAIN"}
_SECTIONS = ("ingredients", "direct_contains", "cross_contact")
_HANGUL_NAME = re.compile(r"[가-힣]{3,32}")


class IngredientTextNotFound(ValueError):
    """The OCR did not provide an accepted ingredient name for analysis."""

    status_code = 422
    code = "TEXT_NOT_FOUND"

    def as_response(self) -> dict[str, str]:
        return {"code": self.code, "message": str(self)}


def _line_score(line: dict) -> float | None:
    status = line.get("refinement_status")
    if status == "needs_confirmation":
        return None
    if status == "confirmed_by_retry":
        confidence = line.get("confirmed_retry_confidence", line["confidence"])
    elif line.get("needs_review", False):
        return None
    else:
        confidence = line["confidence"]
    return confidence if REVIEW_THRESHOLD <= confidence <= 1 else None


def _unresolved_wrap_spans(
    lines: list[dict], region: tuple[int, int, int, int], vocabulary: IngredientVocabulary,
) -> dict[str, list[tuple[int, int]]]:
    # A skewed box can be taller than the printed row. Use the polygon's
    # rectified height when locating adjacent rows in the same column.
    aligned = []
    for line in lines:
        line = {**line, "text": line["text"].replace("|", " ")}
        if line.get("polygon"):
            left, top, right, bottom = line["bbox"]
            center_y = (top + bottom) / 2
            half_height = line_strip(line).height / 2
            line = {**line, "bbox": [left, center_y - half_height, right, center_y + half_height]}
        aligned.append(line)
    aligned_text = {line["id"]: line["text"] for line in aligned}
    exact = lru_cache(maxsize=1024)(vocabulary.exact)
    spans = defaultdict(list)
    for join in suggest_line_joins(aligned, region, keep_phrase=True):
        tail, head = join["source_fragments"]
        tail_key, head_key = (normalize_term(next(ingredient_name_spans(piece), ("", 0, 0))[0])
                              for piece in (tail, head))
        if not tail_key or not head_key:
            continue
        joined = tail_key + head_key
        if exact(joined) is None:
            # Evidence of an incomplete compound disqualifies edge fragments.
            # It does not authorize exporting the hypothesized full spelling.
            if (exact(tail_key) is None) == (exact(head_key) is None) or not _HANGUL_NAME.fullmatch(joined):
                continue
            if not vocabulary.has_longer_term(joined) and not any(
                entry["jamo_substitutions"] == 1 for entry in vocabulary.alternatives(joined)
            ):
                continue
        upper_id, lower_id = join["source_line_ids"]
        end = len(aligned_text[upper_id].rstrip())
        start = len(aligned_text[lower_id]) - len(aligned_text[lower_id].lstrip())
        spans[upper_id].append((end - len(tail), end))
        spans[lower_id].append((start, start + len(head)))
    return spans


def _vocabulary_ingredients(result: dict, vocabulary: IngredientVocabulary,
                            retry_evidence: list[dict] | None) -> tuple[list[str], float]:
    post = result.get("ingredient_postprocessing")
    if not post or not post.get("ingredient_region_bbox"):
        raise IngredientTextNotFound("사진에서 원재료 영역을 확인하지 못했습니다.")
    ocr = result["ocr"]
    region = tuple(post["ingredient_region_bbox"])
    excluded = tuple(map(tuple, post.get("excluded_regions_bbox", ())))
    current = correct_ingredient_ocr(
        ocr, vocabulary, region, exclude_regions=excluded,
        source_line_ids=set(post["source_line_ids"]) if "source_line_ids" in post else None,
    )["ingredient_postprocessing"]
    selected = {row["id"] for row in current["corrected_ingredient_lines"]}
    lines = {row["id"]: row for row in ocr["items"] if row["id"] in selected}
    blocked = _unresolved_wrap_spans(list(lines.values()), region, vocabulary)
    for fragment in post.get("clipped_fragments", ()):
        for line_id, span in zip(fragment["source_line_ids"], fragment["source_char_spans"], strict=True):
            blocked[line_id].append(tuple(span))

    packets = {"label": result.get("label_retry", ocr.get("label_retry")),
               "ingredient": result.get("ingredient_retry"), "focused": result.get("focused_retry")}
    reviewed = resolve_retry_ingredients(lines, vocabulary, packets, region, excluded, blocked)
    selected_words = defaultdict(list)
    for match in current["matched_ingredient_terms"]:
        line_id, = match["source_line_ids"]
        (start, end), = match["source_char_spans"]
        if any(start < cut_end and end > cut_start for cut_start, cut_end in blocked.get(line_id, ())):
            continue
        score = _line_score(lines[line_id])
        if score is not None:
            selected_words[line_id].append((match["term_key"], match["display_name"], (start, end), score))

    accepted_by_line = defaultdict(list)
    for decision in reviewed:
        if decision["status"] == "accepted":
            accepted_by_line[decision["source_line_id"]].append(decision)

    names = {}
    scores = {}
    for line_id, line in lines.items():
        words = selected_words[line_id]
        if pending := accepted_by_line[line_id]:
            strip = line_strip(line)
            words = [(key, name, word_interval(line, span, strip), score) for key, name, span, score in words]
            for decision in pending:
                choice = decision["candidates"][0]
                key, interval = choice["term_key"], decision["interval"]
                same_place = [word for word in words if position_overlap(word[2], interval) >= 0.70]
                if any(word[0] == key for word in words):
                    decision["status"] = "already_present"
                    continue
                if same_place and choice["exact_count"] < 2:
                    decision["status"] = "needs_confirmation"
                    continue
                words = [word for word in words if word not in same_place]
                words.append((key, choice["display_name"], interval, choice["confidence"]))
                if same_place:
                    decision["replaced"] = [word[1] for word in same_place]
            words.sort(key=lambda word: word[2][0])
        for key, name, _, score in words:
            names.setdefault(key, name)
            scores[line_id] = max(scores.get(line_id, 0), score)
    if retry_evidence is not None:
        retry_evidence.extend(reviewed)
    if not names:
        raise IngredientTextNotFound("사진에서 사전과 정확히 일치한 원재료명을 찾지 못했습니다.")
    return list(names.values()), round(fmean(scores.values()), 6)


def _photo_text(result: dict) -> str:
    if sections := result.get("sections"):
        return "\n\n".join(text for section in _SECTIONS if (text := sections.get(section, {}).get("text")))
    return result["ocr"]["text"]


def _detection_fields(entry: Mapping) -> dict:
    fields = {key: entry[key] for key in ("allergen", "matchedText", "source")}
    if any(not isinstance(value, str) or not value.strip() for value in fields.values()):
        raise ValueError("Allergen evidence requires an allergen, matched text, and source")
    if not isinstance(entry.get("userAllergic"), bool):
        raise ValueError("Allergen evidence requires a boolean userAllergic value")
    return {**fields, "userAllergic": entry["userAllergic"]}


def _detection_entries(result: dict, detected: Iterable[Mapping], user_allergens: Iterable[str] | None) -> list[dict]:
    detections = [_detection_fields(entry) for entry in detected]
    selected = {normalize_term(name) for name in user_allergens or ()}
    for entry in detections:
        if normalize_term(entry["allergen"]) in selected:
            entry["userAllergic"] = True
    statement = (result.get("sections") or {}).get("direct_contains", {})
    if statement.get("status") not in {"ocr_text", "visual_confirmation"}:
        return detections
    text = statement.get("text") or ""
    selected.update(normalize_term(entry["allergen"]) for entry in detections if entry["userAllergic"])
    declared = {normalize_term(entry["allergen"]) for entry in detections if entry["source"] == "label_notice"}
    for name in direct_contains_names(text):
        key = normalize_term(name)
        if key not in declared:
            detections.append({"allergen": name, "matchedText": text, "source": "label_notice",
                               "userAllergic": key in selected})
    return detections


def _cross_check_fields(cross_check: Mapping | None) -> dict:
    if cross_check is None or cross_check["used"] is False:
        return {"used": False, "provider": None, "agrees": None}
    provider = cross_check["provider"]
    if cross_check["used"] is not True or not isinstance(provider, str) or not provider.strip():
        raise ValueError("A completed cross-check requires its provider")
    agrees = cross_check["agrees"]
    if not isinstance(agrees, bool):
        raise ValueError("A completed cross-check requires a boolean agrees value")
    return {"used": True, "provider": provider, "agrees": agrees}


def build_analysis_response(
    result: dict,
    vocabulary: IngredientVocabulary,
    *,
    request_id: str | None = None,
    detected: Iterable[Mapping] = (),
    user_allergens: Iterable[str] | None = None,
    verdict: str = "UNCERTAIN",
    cross_check: Mapping | None = None,
    retry_evidence: list[dict] | None = None,
) -> dict:
    """Serialize OCR output and any completed analysis supplied by the caller."""
    if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()):
        raise ValueError("The request ID must be a nonempty string")
    if verdict not in _VERDICTS:
        raise ValueError("Invalid analysis verdict")
    ingredients, confidence = _vocabulary_ingredients(result, vocabulary, retry_evidence)
    return {
        "requestId": request_id or uuid4().hex,
        "ocrText": _photo_text(result),
        "ingredients": ingredients,
        "detected": _detection_entries(result, detected, user_allergens),
        "verdict": verdict,
        "crossCheck": _cross_check_fields(cross_check),
        "confidence": confidence,
    }


def load_retry_packet(path: Path, field: str, ocr: dict) -> dict | None:
    """Read an embedded retry packet or a saved retry record for the same photo."""
    saved = json.loads(path.read_bytes())
    if saved.get("input_sha256", ocr.get("input_sha256")) != ocr.get("input_sha256"):
        raise ValueError("Retry evidence belongs to a different image")
    packet = saved.get(field, saved)
    if packet is None:
        return None
    if "attempts" not in packet or packet.get("coordinate_space", ocr["coordinate_space"]) != ocr["coordinate_space"]:
        raise ValueError("Retry evidence must use the OCR original-image coordinates")
    return packet


def main() -> None:
    parser = argparse.ArgumentParser(description="Export reviewed OCR in the team's analyze response format.")
    parser.add_argument("result_json", type=Path)
    parser.add_argument("--vocabulary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--request-id")
    parser.add_argument("--label-retry", type=Path, help="Saved sliding OCR evidence")
    parser.add_argument("--ingredient-retry", type=Path, help="Saved ingredient OCR evidence")
    parser.add_argument("--focused-retry", type=Path, help="Saved OCR evidence from isolated ingredient regions")
    args = parser.parse_args()
    status = 200
    try:
        result = json.loads(args.result_json.read_bytes())
        for field, path in (("label_retry", args.label_retry), ("ingredient_retry", args.ingredient_retry),
                            ("focused_retry", args.focused_retry)):
            if path is not None:
                result[field] = load_retry_packet(path, field, result["ocr"])
        with IngredientVocabulary(args.vocabulary) as vocabulary:
            try:
                body = build_analysis_response(result, vocabulary, request_id=args.request_id)
            except IngredientTextNotFound as error:
                status = error.status_code
                body = error.as_response()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(body, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Analysis export failed: {error}\n")
    print(f"Saved HTTP {status} analysis response.")


if __name__ == "__main__":
    main()
