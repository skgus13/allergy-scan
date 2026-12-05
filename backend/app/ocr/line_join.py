"""Conservative candidates for ingredient names split across OCR text lines.

The helper never changes OCR source text or claims that a candidate is correct.
It requires an ingredient-region box so nearby nutrition/notice columns are not
silently joined into ingredient text.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from statistics import median
import re
import unicodedata
from typing import Any

_TAIL = re.compile(r"[가-힣A-Za-z0-9]+-?$")
_HEAD = re.compile(r"^[가-힣A-Za-z0-9]+")
_KEEP = re.compile(r"[^가-힣a-z0-9]")
_DELIMITERS = r",，、;；:：()\[\]{}（）［］｛｝\r\n"
_BOUNDARY = re.compile(rf"[{_DELIMITERS}]")
_NAME_FIELD = re.compile(rf"[^{_DELIMITERS}]+")
_INGREDIENT_HEADING = re.compile(r"^\s*(?:원재료|원료)\s*명(?:\s*및\s*함량)?\s*[:：]?\s*")
_OTHER_LABEL = re.compile(r"함유|혼입\s*가능|같은\s*(?:제조\s*)?시설|영양\s*정보|제조하고\s*있습니다")
_PERCENT_SUFFIX = re.compile(r"\s+[0-9]+(?:\.[0-9]+)?\s*[%％]\s*$")
_ORIGIN_SUFFIX = re.compile(
    r"\s*[/／·ㆍ]\s*(?:국내|국|외국|수입|미국|중국|일본|호주|뉴질랜드|캐나다|유럽|베트남|태국"
    r"|필리핀|인도네시아|말레이시아|브라질|칠레|스페인|이탈리아|프랑스|독일"
    r"|인도|러시아|튀르키예|터키|아르헨티나|한국)산\s*$"
)


def normalize_term(text: str) -> str:
    """Normalize spacing/punctuation for candidate lookup, never for display."""

    return _KEEP.sub("", unicodedata.normalize("NFKC", text).casefold())


def ingredient_body_start(text: str) -> int:
    heading = _INGREDIENT_HEADING.match(text)
    return heading.end() if heading else 0


def is_other_label(text: str) -> bool:
    return _OTHER_LABEL.search(text) is not None


def ingredient_name_spans(text: str) -> Iterable[tuple[str, int, int]]:
    """Yield complete delimited names and their unmodified OCR offsets."""
    for field in _NAME_FIELD.finditer(text, ingredient_body_start(text)):
        value = _PERCENT_SUFFIX.sub("", field.group())
        value = _ORIGIN_SUFFIX.sub("", value)
        name = value.strip()
        if name:
            start = field.start() + len(value) - len(value.lstrip())
            yield name, start, start + len(name)


def _inside_region(item: Mapping[str, Any], region_bbox: tuple[int, int, int, int]) -> bool:
    x1, y1, x2, y2 = item["bbox"]
    rx1, ry1, rx2, ry2 = region_bbox
    return rx1 <= (x1 + x2) / 2 <= rx2 and ry1 <= (y1 + y2) / 2 <= ry2


def suggest_line_joins(
    items: Iterable[Mapping[str, Any]],
    ingredient_region_bbox: tuple[int, int, int, int],
    *, keep_phrase: bool = False,
) -> list[dict[str, Any]]:
    """Suggest adjacent same-column fragments for human/registry review.

    The region is an original-image [x1, y1, x2, y2] ingredient paragraph.
    Every result is a candidate; it is not a corrected ingredient list.
    """

    rx1, ry1, rx2, ry2 = ingredient_region_bbox
    if rx1 >= rx2 or ry1 >= ry2:
        raise ValueError("ingredient_region_bbox must have positive width and height")
    selected = [item for item in items if _inside_region(item, ingredient_region_bbox)
                and not is_other_label(str(item["text"]))]
    if len(selected) < 2:
        return []
    typical_height = median(max(1, item["bbox"][3] - item["bbox"][1]) for item in selected)
    ordered = sorted(selected, key=lambda item: (item["bbox"][1], item["bbox"][0]))
    candidates: list[dict[str, Any]] = []
    for upper in ordered:
        upper_text = str(upper["text"]).strip()
        upper_tail = _TAIL.search(upper_text)
        if upper_tail is None:
            continue
        ux1, uy1, ux2, uy2 = upper["bbox"]
        upper_width = max(1, ux2 - ux1)
        followers = []
        for lower in ordered:
            if lower["id"] == upper["id"]:
                continue
            lower_text = str(lower["text"]).strip()
            lower_head = _HEAD.match(lower_text)
            if lower_head is None:
                continue
            lx1, ly1, lx2, ly2 = lower["bbox"]
            lower_width = max(1, lx2 - lx1)
            if ly1 - uy1 < 0.45 * typical_height:
                continue  # Same physical row or a side-by-side text box.
            vertical_gap = ly1 - uy2
            if vertical_gap < -0.5 * typical_height or vertical_gap > 1.5 * typical_height:
                continue
            overlap = max(0, min(ux2, lx2) - max(ux1, lx1))
            if overlap / min(upper_width, lower_width) < 0.45:
                continue
            if abs(ux1 - lx1) > max(25, 0.30 * min(upper_width, lower_width)):
                continue
            head = _BOUNDARY.split(lower_text, maxsplit=1)[0].strip() if keep_phrase else lower_head.group()
            followers.append((ly1 - uy1, abs(ux1 - lx1), lower, head))
        if not followers:
            continue
        _, _, lower, head = min(followers, key=lambda entry: (entry[0], entry[1]))
        tail = _BOUNDARY.split(upper_text)[-1].strip() if keep_phrase else upper_tail.group()
        candidates.append(
            {
                "candidate_text": tail + head,
                "source_line_ids": [upper["id"], lower["id"]],
                "source_fragments": [tail, head],
                "source_bboxes": [list(upper["bbox"]), list(lower["bbox"])],
                "status": "needs_confirmation",
                "reason": "same_ingredient_region_column_and_adjacent_rows",
            }
        )
    return candidates


def find_term_evidence(
    items: Iterable[Mapping[str, Any]],
    term: str,
    ingredient_region_bbox: tuple[int, int, int, int],
) -> dict[str, Any] | None:
    """Find an official term in one OCR line or a two-line candidate.

    A returned match is textual evidence only. It does not prove OCR accuracy,
    current product formulation, or allergen safety.
    """

    normalized = normalize_term(term)
    if not normalized:
        raise ValueError("term has no searchable letters or digits")
    selected = [item for item in items if _inside_region(item, ingredient_region_bbox)
                and not is_other_label(str(item["text"]))]
    for item in selected:
        if any(normalized == normalize_term(name) for name, _, _ in ingredient_name_spans(str(item["text"]))):
            return {
                "term": term,
                "evidence_type": "single_line",
                "source_line_ids": [item["id"]],
                "source_bboxes": [list(item["bbox"])],
            }
    for candidate in suggest_line_joins(selected, ingredient_region_bbox, keep_phrase=True):
        if normalized == normalize_term(candidate["candidate_text"]):
            return {
                "term": term,
                "evidence_type": "line_join_candidate",
                "source_line_ids": candidate["source_line_ids"],
                "source_bboxes": candidate["source_bboxes"],
                "candidate_text": candidate["candidate_text"],
                "status": "needs_confirmation",
            }
    return None
