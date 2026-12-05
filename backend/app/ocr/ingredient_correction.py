"""Match printed ingredient names and offer vocabulary candidates for review."""

from __future__ import annotations

import argparse
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from .bbox_retry import (
    LineStrip, RetryWindow, exclusion_shapes, internal_window_edges, line_strip, missing_row_bands, overlaps, padded_windows,
    prepare_probe, prepare_window,
)
from .line_join import ingredient_name_spans, is_other_label, normalize_term, suggest_line_joins
from .preprocessing import _decode_image
from .progressive_retry import DEFAULT_RETRY_BUDGET, RETRY_SCALES, run_progressive
from .recognition import REVIEW_THRESHOLD, recognize_prepared
from .registry_names import reported_ingredient_view

_WORD = re.compile(r"[가-힣A-Za-z0-9]+(?:-[가-힣A-Za-z0-9]+)*")
_HANGUL = re.compile(r"[가-힣]{4,32}")
_NUMBERED_HANGUL = re.compile(r"[가-힣]+[0-9][가-힣0-9]*")
_COLOR_BASE = r"식용색소[가-힣]{1,12}제"
_NUMBERED_COLOR = re.compile(rf"(?:(?<![가-힣])|(?<=착색료))(?P<base>{_COLOR_BASE})\s*"
                             r"(?P<number>[0-9]{1,3})\s*(?P<unit>[호회])(?=$|\W|[착작학][색책])")
_LABEL_DESCRIPTORS = {"감미료", "보존료", "착색료", "국산", "외국산", "수입산", "국내산"}
_TERM_FIELDS = ("term_key", "display_name", "product_count", "example_report_number", "example_raw_ingredient")
_TERM_SELECT = """SELECT t.term_key, t.display_name, t.product_count, e.report_number, e.raw_ingredient_entry
                  FROM terms AS t JOIN term_examples AS e USING (term_key)"""


def syllable_parts(char: str) -> tuple[int, int, int]:
    code = ord(char) - 0xAC00
    return code // 588, code % 588 // 28, code % 28


@lru_cache(maxsize=1)
def _representative_ingredients() -> dict:
    path = Path(__file__).with_name("representative_ingredients.json")
    return json.loads(path.read_text(encoding="utf-8"))


class IngredientVocabulary:
    """Read C002 terms, the typo index, and verified label spellings."""

    def __init__(self, path: Path):
        self.path = path.resolve()
        self.db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        try:
            self.db.execute(f"{_TERM_SELECT} LIMIT 0")
            self.db.execute("SELECT signature, term_key FROM term_variants LIMIT 0")
        except sqlite3.Error:
            self.db.close()
            raise

    def __enter__(self) -> IngredientVocabulary:
        return self

    def __exit__(self, *_: object) -> None:
        self.db.close()

    def exact(self, key: str) -> dict | None:
        row = self.db.execute(f"{_TERM_SELECT} WHERE t.term_key = ?", (key,)).fetchone()
        if row is not None:
            return dict(zip(_TERM_FIELDS, row, strict=True))
        entry = _representative_ingredients().get(key)
        if entry is None:
            return None
        return {
            "term_key": key, "display_name": key, "product_count": None,
            "example_report_number": None, "example_raw_ingredient": None,
            "vocabulary_source": "verified_spelling",
            "spelling_evidence": dict(entry["spelling_evidence"]),
        }

    def has_longer_term(self, prefix: str) -> bool:
        """Check whether a normalized name could still be a partial reading."""
        return self.db.execute(
            "SELECT 1 FROM terms WHERE term_key GLOB ? LIMIT 1", (prefix + "?*",),
        ).fetchone() is not None

    def alternatives(self, token: str) -> list[dict]:
        """Find terms differing from a Hangul token in one syllable."""
        signatures = sorted({token[:i] + token[i + 1:] for i in range(len(token))})
        placeholders = ",".join("?" for _ in signatures)
        rows = self.db.execute(
            f"""{_TERM_SELECT}
                WHERE t.term_key IN (SELECT term_key FROM term_variants WHERE signature IN ({placeholders}))
                  AND length(t.term_key) = ?""",
            (*signatures, len(token)),
        )
        similar = []
        for row in rows:
            key = row[0]
            changed = [(a, b) for a, b in zip(token, key, strict=True) if a != b]
            if len(changed) != 1 or not _HANGUL.fullmatch(key):
                continue
            a, b = changed[0]
            distance = sum(x != y for x, y in zip(syllable_parts(a), syllable_parts(b), strict=True))
            similar.append({**dict(zip(_TERM_FIELDS, row, strict=True)), "jamo_substitutions": distance})
        return sorted(similar, key=lambda row: (row["jamo_substitutions"], -row["product_count"], row["term_key"]))


def _check_box(ocr: dict, box: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    if x0 < 0 or y0 < 0 or x1 <= x0 or y1 <= y0:
        raise ValueError("The ingredient region must be a positive original-pixel box")
    if x1 > ocr["image_width"] or y1 > ocr["image_height"]:
        raise ValueError("The ingredient region lies outside the original image")


def _inside(item: dict, box: tuple[int, int, int, int]) -> bool:
    x0, y0, x1, y1 = box
    left, top, right, bottom = item["bbox"]
    return x0 <= (left + right) / 2 <= x1 and y0 <= (top + bottom) / 2 <= y1


def _spans(text: str, word_is_known) -> list[tuple[str, int, int]]:
    spans = []
    for word in _WORD.finditer(text):
        token = word.group()
        if _NUMBERED_HANGUL.fullmatch(token) and not word_is_known(normalize_term(token)):
            # A numbered ingredient marker can touch the next token in OCR.
            # Keep the digits in the original text and only inspect Hangul.
            for piece in re.finditer(r"[가-힣]+", token):
                spans.append((piece.group(), word.start() + piece.start(), word.start() + piece.end()))
        else:
            spans.append((token, word.start(), word.end()))
    return spans


def _color_spans(text: str, known) -> dict:
    matches = {}
    for match in _NUMBERED_COLOR.finditer(text):
        term = known(f"{match['base']}{match['number']}호")
        if term:
            matches[match.span()] = (match, term)
    return matches


def _cut_fragment(text: str, start: int, stop: int, cuts: tuple[bool, bool]) -> bool:
    return (cuts[0] and not text[:start].strip()) or (cuts[1] and not text[stop:].strip())


def correct_ingredient_ocr(
    ocr: dict, vocabulary: IngredientVocabulary, region: tuple[int, int, int, int],
    *, exclude_regions: tuple[tuple[int, int, int, int], ...] = (),
    incomplete_line_ends: dict[str, tuple[bool, bool]] | None = None,
    source_line_ids: set[str] | None = None,
) -> dict:
    """Return exact source matches and review candidates without editing the OCR text."""
    known = lru_cache(maxsize=4096)(vocabulary.exact)
    alternatives = lru_cache(maxsize=4096)(vocabulary.alternatives)
    for box in (region, *exclude_regions):
        _check_box(ocr, box)
    items = [item for item in ocr["items"]
             if _inside(item, region) and not is_other_label(item["text"])
             and (source_line_ids is None or item["id"] in source_line_ids)
             and not any(_inside(item, box) for box in exclude_regions)]
    evidence = []
    recognized_terms = []
    unmatched = []
    clipped = []
    for item in items:
        raw = item["text"]
        cuts = (incomplete_line_ends or {}).get(item["id"], (False, False))
        colors = _color_spans(raw, known)
        spans = [(token, start, stop) for token, start, stop in ingredient_name_spans(raw)
                 if not any(start < end and stop > begin for begin, end in colors)]
        spans.extend((raw[start:stop], start, stop) for start, stop in colors)
        for token, start, stop in sorted(spans, key=lambda span: span[1]):
            source = {
                "source_line_ids": [item["id"]], "source_bboxes": [item["bbox"]],
                "source_char_spans": [[start, stop]], "raw_text": token,
            }
            if _cut_fragment(raw, start, stop, cuts):
                clipped.append(source)
                continue
            color = colors.get((start, stop))
            if color:
                match, term = color
                if match["unit"] == "호":
                    recognized_terms.append({**source, **term, "match_type": "exact"})
                else:
                    evidence.append({**source, "candidates": [term], "status": "needs_confirmation",
                                     "reason": "numbered_color_unit"})
                continue
            key = normalize_term(token)
            term = known(key)
            if term is not None:
                recognized_terms.append({**source, **term, "match_type": "exact"})
                continue
            if key in _LABEL_DESCRIPTORS or not re.search(r"[가-힣a-z]", key):
                continue
            unmatched.append({**source, "status": "needs_confirmation"})
            for piece, left, right in _spans(token, known):
                if not _HANGUL.fullmatch(piece) or re.fullmatch(_COLOR_BASE, piece) or known(piece):
                    continue
                candidates = alternatives(piece)
                if not candidates:
                    continue
                distance = candidates[0]["jamo_substitutions"]
                if distance > 1 and (distance > 2 or len(piece) < 7):
                    continue
                tied = [row for row in candidates if row["jamo_substitutions"] == distance]
                evidence.append({
                    **source, "raw_text": piece, "source_char_spans": [[start + left, start + right]],
                    "candidates": tied[:5], "tied_candidate_count": len(tied),
                    "status": "needs_confirmation", "reason": "one_syllable_substitution",
                })

    for split in suggest_line_joins(items, region, keep_phrase=True):
        term = known(normalize_term(split["candidate_text"]))
        if term is not None:
            evidence.append({
                "source_line_ids": split["source_line_ids"], "source_bboxes": split["source_bboxes"],
                "source_fragments": split["source_fragments"], "raw_text": split["candidate_text"],
                "candidates": [term], "status": "needs_confirmation",
                "reason": "registered_term_across_adjacent_lines",
            })
    representatives = _representative_ingredients()
    related_search = [
        {"term_key": key, "related_names": list(representatives[key]["related_search_names"]), "status": "search_only"}
        for key in dict.fromkeys(term["term_key"] for term in recognized_terms)
        if key in representatives
    ]
    return {
        "ocr": ocr,
        "ingredient_postprocessing": {
            "coordinate_space": ocr["coordinate_space"],
            "ingredient_region_bbox": list(region),
            "excluded_regions_bbox": [list(box) for box in exclude_regions],
            **({"source_line_ids": [row["id"] for row in items]} if source_line_ids is not None else {}),
            "vocabulary_path": str(vocabulary.path),
            "corrected_ingredient_lines": [
                {"id": item["id"], "bbox": item["bbox"], "text": item["text"]}
                for item in items
            ],
            "matched_ingredient_terms": recognized_terms,
            "unmatched_ingredient_spans": unmatched,
            "related_search_terms": related_search,
            "corrections_and_suggestions": evidence,
            **({"clipped_fragments": clipped} if incomplete_line_ends else {}),
        },
    }


def _unmatched_fragments(text: str, known) -> list[str]:
    return list(dict.fromkeys(
        word for word, _, _ in ingredient_name_spans(text)
        if re.search(r"[가-힣]{2,}", word) and normalize_term(word) not in _LABEL_DESCRIPTORS
        and known(normalize_term(word)) is None
    ))


def _on_source_row(item: dict, target: LineStrip, source: list[LineStrip]) -> bool:
    left, top, right, bottom = item["bbox"]
    center = ((left + right) / 2, (top + bottom) / 2)
    distance = target.distance_to(center)
    return distance <= target.height * 0.65 and all(
        row.distance_to(center) >= distance for row in source
    )


def _collect_retry_terms(candidates: dict, known_before: set[str], post: dict, attempt: dict,
                         allowed_lines: set[str] | None = None) -> None:
    terms = list(post["matched_ingredient_terms"])
    terms.extend({**entry, **entry["candidates"][0], "match_type": "unit_glyph_review"}
                 for entry in post["corrections_and_suggestions"] if entry["reason"] == "numbered_color_unit")
    seen = set()
    for term in terms:
        if allowed_lines is not None and not allowed_lines.intersection(term["source_line_ids"]):
            continue
        key = term["term_key"]
        if key in known_before or key in seen or not re.search(r"[가-힣]", term["raw_text"]):
            continue
        seen.add(key)
        candidate = candidates.setdefault(key, {
            "name": term["display_name"], "term_key": key,
            "example_report_number": term["example_report_number"],
            "status": "needs_confirmation", "evidence": [],
        })
        candidate["evidence"].append({**term, "retry_id": attempt["id"],
                                      "first_pass_line_id": attempt.get("source_line_id"),
                                      "window_id": attempt["window_id"], "iteration": attempt["iteration"],
                                      "crop_bbox": attempt["crop_bbox"]})


def _unregistered_label_fragments(items: list[dict], cuts: dict, known) -> list[dict]:
    fragments = []
    for item in items:
        raw = item["text"]
        for value, start, stop in ingredient_name_spans(raw):
            key = normalize_term(value)
            if len(key) < 4 or not re.search(r"[가-힣]", key) or known(key) is not None:
                continue
            if _cut_fragment(raw, start, stop, cuts.get(item["id"], (False, False))):
                continue
            fragments.append({"text": value, "source_line_id": item["id"], "bbox": item["bbox"],
                              "status": "needs_confirmation"})
    return fragments


def _wrapped_label_reviews(items: list[dict], region: tuple[int, int, int, int], known) -> list[dict]:
    reviews = []
    for join in suggest_line_joins(items, region, keep_phrase=True):
        tail, head = join["source_fragments"]
        if known(normalize_term(tail)) or not _HANGUL.fullmatch(head):
            continue
        if known(normalize_term(tail + head)):
            reviews.append(join)
            continue
        if known(normalize_term(head)) or len(tail.split()) < 2:
            continue
        # OCR may drop the opening delimiter before a following nested ingredient.
        for split in range(2, len(head) - 2):
            if known(normalize_term(head[split:])):
                reviews.append({**join, "candidate_text": f"{tail} {head[:split]}",
                                "following_registered_term": head[split:],
                                "reason": "possible_missing_delimiter_at_line_wrap"})
                break
    return reviews


def _gap_plans(gaps: list[dict], region: tuple[int, int, int, int]) -> list[tuple[str, tuple]]:
    if not gaps:
        return []
    plans = [("ingredient_region_redetection", region)]
    for gap in gaps:
        left, top, right, bottom = gap["bbox"]
        width = round((right - left) * 0.62)
        plans.extend([("missing_row_window", (left, top, left + width, bottom)),
                      ("missing_row_window", (right - width, top, right, bottom))])
    return plans


def _in_row_gap(item: dict, gaps: list[dict]) -> bool:
    _, top, _, bottom = item["bbox"]
    for gap in gaps:
        low, high = gap["center_y_range"]
        crop_height = gap["bbox"][3] - gap["bbox"][1]
        if low <= (top + bottom) / 2 <= high and bottom - top >= 0.45 * crop_height:
            return True
    return False


def retry_unmatched_ingredients(image_bytes: bytes, result: dict, vocabulary: IngredientVocabulary,
                                *, max_windows: int = DEFAULT_RETRY_BUDGET) -> dict:
    """Reread unresolved ingredient lines and return image-backed candidates."""
    if max_windows < 1:
        raise ValueError("Retry window budget must be positive")
    original = result["ocr"]
    digest = sha256(image_bytes).hexdigest()
    if digest != original["input_sha256"] or original["coordinate_space"] != "exif_transposed_original":
        raise ValueError("Retry requires the original image and its original-coordinate OCR JSON")
    post = result["ingredient_postprocessing"]
    region = tuple(post["ingredient_region_bbox"])
    protected = tuple(map(tuple, post["excluded_regions_bbox"]))
    if "unmatched_ingredient_spans" not in post:
        post = correct_ingredient_ocr(original, vocabulary, region,
                                      exclude_regions=protected,
                                      source_line_ids=set(post["source_line_ids"]) if "source_line_ids" in post else None,
                                      )["ingredient_postprocessing"]
    raw = {item["id"]: item for item in original["items"]}
    known = lru_cache(maxsize=4096)(vocabulary.exact)
    reviews = {line_id for entry in post["corrections_and_suggestions"] if entry["status"] == "needs_confirmation"
               for line_id in entry["source_line_ids"]}
    targets = []
    for line in post["corrected_ingredient_lines"]:
        item = raw[line["id"]]
        unresolved = _unmatched_fragments(item["text"], known)
        if unresolved or item["confidence"] < REVIEW_THRESHOLD or line["id"] in reviews:
            targets.append((item, unresolved))
    targets.sort(key=lambda pair: (-len(pair[1]), pair[0]["confidence"], pair[0]["bbox"][1]))
    source_items = [raw[line["id"]] for line in post["corrected_ingredient_lines"]]
    strips = {item["id"]: line_strip(item) for item in source_items}
    source_rows = list(strips.values())
    gaps = missing_row_bands(source_items, region)
    probes = _gap_plans(gaps, region) if source_items else [("ingredient_region_redetection", region)]
    masks = exclusion_shapes(original["items"], protected) if probes else []
    planned = []
    line_windows: dict[tuple[str, tuple[int, int, int, int]], RetryWindow] = {}
    for line, _ in targets:
        for window in padded_windows(strips[line["id"]], region):
            if any(overlaps(window.source_box, area) for area in protected):
                continue
            x0, y0, x1, y1 = window.strip_box
            line_windows[(line["id"], window.strip_box)] = window
            planned.append({"source_line_id": line["id"], "crop_bbox": list(window.source_box),
                            "crop_polygon": window.source_polygon, "window_in_rectified_line": list(window.strip_box),
                            "native_size": (x1 - x0, y1 - y0)})
    probe_specs = [{"source_line_id": None, "crop_bbox": list(box), "strategy": strategy,
                    "native_size": (box[2] - box[0], box[3] - box[1])} for strategy, box in probes]
    reserved = min(len(probes), max(1, max_windows // 4))
    line_limit = max_windows - reserved
    windows = planned[:line_limit] + probe_specs + planned[line_limit:]
    by_line: dict[str, set[str]] = {}
    for term in post["matched_ingredient_terms"]:
        if term["match_type"] != "exact":
            continue
        for line_id in term["source_line_ids"]:
            by_line.setdefault(line_id, set()).add(term["term_key"])
    known_before = {key for keys in by_line.values() for key in keys}
    vocabulary_pending = {row["id"] for row, words in targets if words} | reviews
    candidates: dict[str, dict] = {}
    reports: dict[str, tuple[dict, set[str] | None]] = {}
    if windows:
        image = _decode_image(image_bytes)
        if image.shape[1::-1] != (original["image_width"], original["image_height"]):
            raise ValueError("Retry image dimensions differ from the OCR coordinate canvas")

    def prepare(spec, scale):
        line_id = spec["source_line_id"]
        if line_id is None:
            return prepare_probe(image, tuple(spec["crop_bbox"]), masks, scale=scale)
        window = line_windows[(line_id, tuple(spec["window_in_rectified_line"]))]
        return prepare_window(image, window, strips[line_id], region, scale=scale)

    def inspect(spec, reread, attempt_id):
        line_id = spec["source_line_id"]
        strategy = spec.get("strategy")
        box = spec["crop_bbox"]
        kept = []
        cuts: dict[str, tuple[bool, bool]] = {}
        newly_detected: list[str] = []
        for item in reread["items"]:
            if not _inside(item, region) or is_other_label(item["text"]) or any(_inside(item, area) for area in protected):
                continue
            item_id = f"{attempt_id}_{item['id']}"
            if line_id is not None:
                strip = strips[line_id]
                if not _on_source_row(item, strip, source_rows):
                    continue
                window = line_windows[(line_id, tuple(spec["window_in_rectified_line"]))]
                cuts[item_id] = internal_window_edges(item, window, strip)
            else:
                in_gap = not source_rows or _in_row_gap(item, gaps)
                if not in_gap and (strategy == "missing_row_window" or
                                   not any(_on_source_row(item, row, source_rows) for row in source_rows)):
                    continue
                x0, y0, x1, y1 = item["bbox"]
                margin = max(2, (y1 - y0) * 0.25)
                cuts[item_id] = (box[0] > region[0] and x0 <= box[0] + margin,
                                 box[2] < region[2] and x1 >= box[2] - margin)
                if in_gap:
                    newly_detected.append(item_id)
            kept.append({**item, "id": item_id})
        corrected = correct_ingredient_ocr({**reread, "items": kept}, vocabulary, region,
                                            exclude_regions=protected,
                                            incomplete_line_ends=cuts)["ingredient_postprocessing"]
        allowed = set(newly_detected) if line_id is None else None
        reports[attempt_id] = corrected, allowed
        clipped_fragments = corrected.get("clipped_fragments", [])
        evidence = {"ocr_items": reread["items"], "aligned_items": kept,
                    "corrected_ingredient_lines": corrected["corrected_ingredient_lines"],
                    "clipped_fragments": clipped_fragments}
        if line_id is None:
            evidence.update(newly_detected_line_ids=newly_detected,
                            unregistered_label_fragments=_unregistered_label_fragments(kept, cuts, known))
        if strategy == "ingredient_region_redetection":
            evidence["line_wrap_reviews"] = _wrapped_label_reviews(kept, region, known)
        agreement = [item for item in kept if allowed is None or item["id"] in allowed]
        agreement_ids = {item["id"] for item in agreement}
        if any(agreement_ids.intersection(fragment["source_line_ids"]) for fragment in clipped_fragments):
            agreement = []
        if line_id in vocabulary_pending and not any(
            term["match_type"] == "exact" and term["term_key"] not in by_line.get(line_id, set())
            for term in corrected["matched_ingredient_terms"]
        ):
            agreement = []
        return evidence, agreement

    attempt_outputs, window_results = run_progressive(
        windows, prepare=prepare, read=lambda prepared: recognize_prepared(prepared, digest),
        inspect=inspect, max_calls=max_windows,
    )
    for attempt in attempt_outputs:
        if attempt["id"] in reports:
            corrected, allowed = reports[attempt["id"]]
            _collect_retry_terms(candidates, known_before, corrected, attempt, allowed)
    return {
        "coordinate_space": original["coordinate_space"],
        "target_lines": [{"id": row["id"], "bbox": row["bbox"], "unmatched_fragments": words}
                         for row, words in targets],
        "planned_window_count": len(windows), "window_budget": max_windows,
        "retry_scales": list(RETRY_SCALES), "windows": window_results,
        "missing_row_bands": gaps,
        "redetection_exclusion_polygons": masks,
        "attempts": attempt_outputs, "new_term_candidates": list(candidates.values()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply the local C002 vocabulary to saved ingredient OCR.")
    parser.add_argument("ocr_json", type=Path)
    parser.add_argument("--vocabulary", type=Path, required=True)
    parser.add_argument("--ingredient-region", type=int, nargs=4, required=True, metavar=("X0", "Y0", "X1", "Y1"))
    parser.add_argument("--exclude-region", type=int, nargs=4, action="append", default=[],
                        metavar=("X0", "Y0", "X1", "Y1"), help="Protect an overlapping non-ingredient label")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--c002-record", type=Path, help="Saved C002 response or product row")
    parser.add_argument("--report-number", help="Confirmed product report number")
    parser.add_argument("--registry-alias", action="append", default=[], metavar="PACKAGE=REPORTED",
                        help="Use a verified package spelling for this product only")
    parser.add_argument("--retry-image", type=Path, help="Reread unmatched ingredient lines in the original image")
    parser.add_argument("--retry-max-windows", type=int, default=DEFAULT_RETRY_BUDGET,
                        help="Maximum retry OCR calls per image across all zoom levels")
    args = parser.parse_args()
    if args.output.resolve() == args.ocr_json.resolve():
        parser.error("--output must differ from the raw OCR JSON")
    if bool(args.c002_record) != bool(args.report_number) or (args.registry_alias and not args.c002_record):
        parser.error("--c002-record and --report-number are required together for reported names")
    try:
        ocr = json.loads(args.ocr_json.read_bytes())
        with IngredientVocabulary(args.vocabulary) as vocabulary:
            result = correct_ingredient_ocr(ocr, vocabulary, tuple(args.ingredient_region),
                                            exclude_regions=tuple(map(tuple, args.exclude_region)))
            if args.retry_image:
                result["ingredient_retry"] = retry_unmatched_ingredients(
                    args.retry_image.read_bytes(), result, vocabulary, max_windows=args.retry_max_windows
                )
        if args.c002_record:
            aliases = {}
            for definition in args.registry_alias:
                label, separator, reported = definition.partition("=")
                if not separator or not label.strip() or not reported.strip() or label.strip() in aliases:
                    raise ValueError("--registry-alias must specify one PACKAGE=REPORTED per package spelling")
                aliases[label.strip()] = reported.strip()
            data = args.c002_record.read_bytes()
            view = reported_ingredient_view(result, json.loads(data), args.report_number, aliases)
            result["reported_ingredients"] = {**view, "source_sha256": sha256(data).hexdigest()}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f"Ingredient correction failed: {exc}\n")
    print("Ingredient candidates saved.")


if __name__ == "__main__":
    main()
