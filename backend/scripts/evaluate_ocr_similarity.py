"""Evaluate OCR text against a frozen visual transcription.

This reports character similarity for a specified image region. The reference
must be selected and frozen before running OCR variants for a final claim.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
import unicodedata

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.ocr import OcrOptions, recognize_image  # noqa: E402


def normalize_for_similarity(text: str) -> str:
    """NFKC + remove whitespace; retain punctuation, digits, and case."""

    return "".join(char for char in unicodedata.normalize("NFKC", text) if not char.isspace())


def edit_distance(reference: str, prediction: str) -> int:
    """Levenshtein distance with memory proportional to the shorter string."""

    if len(reference) < len(prediction):
        reference, prediction = prediction, reference
    previous = list(range(len(prediction) + 1))
    for row_index, ref_char in enumerate(reference, 1):
        current = [row_index]
        for col_index, pred_char in enumerate(prediction, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[col_index] + 1,
                    previous[col_index - 1] + (ref_char != pred_char),
                )
            )
        previous = current
    return previous[-1]


def score(reference: str, prediction: str) -> dict[str, float | int]:
    normalized_reference = normalize_for_similarity(reference)
    normalized_prediction = normalize_for_similarity(prediction)
    if not normalized_reference:
        raise ValueError("Reference becomes empty after normalization")
    distance = edit_distance(normalized_reference, normalized_prediction)
    return {
        "reference_characters": len(normalized_reference),
        "prediction_characters": len(normalized_prediction),
        "edit_distance": distance,
        "similarity": round(max(0.0, 1.0 - distance / len(normalized_reference)), 6),
    }


def aggregate_segment_scores(segment_scores: list[dict[str, float | int]]) -> dict[str, float | int]:
    if not segment_scores:
        raise ValueError("At least one segment is required")
    reference_characters = sum(int(part["reference_characters"]) for part in segment_scores)
    prediction_characters = sum(int(part["prediction_characters"]) for part in segment_scores)
    distance = sum(int(part["edit_distance"]) for part in segment_scores)
    return {
        "reference_characters": reference_characters,
        "prediction_characters": prediction_characters,
        "edit_distance": distance,
        "similarity": round(max(0.0, 1.0 - distance / reference_characters), 6),
    }


def put_ingredient_heading_first(text: str) -> str:
    """Place a standalone left-column heading before its ingredient paragraph."""

    lines = text.splitlines()
    headings = [line for line in lines if line.strip() == "원재료명"]
    if not headings:
        return text
    return "\n".join(headings + [line for line in lines if line.strip() != "원재료명"])


def items_in_target_box(items: list[dict], target_box_xyxy: list[int]) -> list[dict]:
    """Keep OCR lines whose box center falls inside a preselected crop-local box."""

    x1, y1, x2, y2 = target_box_xyxy
    if x1 >= x2 or y1 >= y2:
        raise ValueError("target_box_xyxy must have positive width and height")
    return [
        item for item in items
        if x1 <= (item["bbox"][0] + item["bbox"][2]) / 2 < x2
        and y1 <= (item["bbox"][1] + item["bbox"][3]) / 2 < y2
    ]


def items_outside_boxes(items: list[dict], exclude_boxes_xyxy: list[list[int]]) -> list[dict]:
    """Remove OCR lines whose center falls in any preselected exclusion box."""
    excluded_ids = {
        item["id"]
        for box in exclude_boxes_xyxy
        for item in items_in_target_box(items, box)
    }
    return [item for item in items if item["id"] not in excluded_ids]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("reference_json", type=Path, help="Frozen or provisional ROI reference JSON")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--min-characters", type=int, default=50)
    parser.add_argument("--enhance-contrast", action="store_true")
    parser.add_argument("--ingredient-heading-first", action="store_true")
    parser.add_argument("--image-id", action="append", help="Evaluate only selected image IDs; repeatable")
    args = parser.parse_args()
    reference_path = args.reference_json.resolve()
    reference_root = reference_path.parent
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    records = []
    ocr_cache: dict[str, dict] = {}
    for item in reference["items"]:
        if item.get("status") != "eligible":
            continue
        if args.image_id and item["image_id"] not in args.image_id:
            continue
        segments = item.get("segments") or [
            {
                "segment_id": "full_roi",
                "crop_path": item["crop_path"],
                "crop_sha256": item["crop_sha256"],
                "transcript": "".join(item["transcript_lines"]),
            }
        ]
        segment_results = []
        for segment in segments:
            crop_path = reference_root / segment["crop_path"]
            crop_bytes = crop_path.read_bytes()
            crop_digest = sha256(crop_bytes).hexdigest()
            if crop_digest != segment["crop_sha256"]:
                raise ValueError(f"Crop hash mismatch: {item['image_id']}/{segment['segment_id']}")
            if crop_digest not in ocr_cache:
                ocr_cache[crop_digest] = recognize_image(crop_bytes, OcrOptions(enhance_contrast=args.enhance_contrast))
            ocr_result = ocr_cache[crop_digest]
            selected_items = (
                items_in_target_box(ocr_result["items"], segment["target_box_xyxy"])
                if "target_box_xyxy" in segment else ocr_result["items"]
            )
            selected_items = items_outside_boxes(selected_items, segment.get("exclude_boxes_xyxy", []))
            prediction_text = "\n".join(item["text"] for item in selected_items)
            if args.ingredient_heading_first:
                prediction_text = put_ingredient_heading_first(prediction_text)
            part_metric = score(segment["transcript"], prediction_text)
            segment_results.append(
                {
                    "segment_id": segment["segment_id"],
                    "crop_path_from_reference": segment["crop_path"],
                    "crop_sha256": segment["crop_sha256"],
                    "reference_text": segment["transcript"],
                    "prediction_text": prediction_text,
                    "selected_ocr_line_ids": [item["id"] for item in selected_items],
                    "all_ocr_lines": [
                        {"id": line["id"], "text": line["text"], "bbox": line["bbox"], "confidence": line["confidence"]}
                        for line in ocr_result["items"]
                    ],
                    "target_box_xyxy": segment.get("target_box_xyxy"),
                    "exclude_boxes_xyxy": segment.get("exclude_boxes_xyxy", []),
                    **part_metric,
                }
            )
        metric = aggregate_segment_scores(segment_results)
        records.append(
            {
                "image_id": item["image_id"],
                "reference_status": "provisional_single_annotator_ocr_assisted" if reference.get("ground_truth_version") == "strict_ingredient_allergen_roi_v2" else item.get("reference_status", "as_declared_in_reference"),
                "minimum_characters_met": metric["reference_characters"] >= args.min_characters,
                "segments": segment_results,
                **metric,
            }
        )
        print(f"{item['image_id']}: {metric['similarity']:.4%} ({metric['edit_distance']}/{metric['reference_characters']} edits)", flush=True)
    output = {
        "reference_path": str(reference_path),
        "reference_sha256": sha256(reference_path.read_bytes()).hexdigest(),
        "normalization": "Unicode NFKC; remove all whitespace; preserve punctuation, digits, and case",
        "metric": "max(0, 1 - Levenshtein(reference, prediction) / len(reference))",
        "minimum_reference_characters_per_image": args.min_characters,
        "evaluation_scope": "Only status=eligible saved ROI crops; not full images",
        "variant": {"enhance_contrast": args.enhance_contrast, "ingredient_heading_first": args.ingredient_heading_first},
        "records": records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
