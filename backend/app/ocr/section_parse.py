"""Extract a detected facility statement while retaining its source text.

This only locates explicit sentence boundaries. It does not repair OCR spelling,
insert allergens, or establish that the statement is factually correct.
"""

from __future__ import annotations

import re
from typing import Any
from unicodedata import normalize

_END = re.compile(r"(?:제조하고있습니다|생산하였습니다|생산합니다)")
_OPENING = re.compile(r"(?:이제품은|본제품은)")
_MAY_CONTAIN_END = re.compile(r"혼입가능성있음")
_USED_PRODUCT = re.compile(r"[을를]사용한제품")
_BULLETS = "•·*"
# Printed names used for separator suggestions and explicit contains notices.
# Source context: https://www.foodsafetykorea.go.kr/portal/board/boardDetail.do?bbs_no=bbs001&menu_grp=MENU_NEW01&menu_no=3120&ntctxt_no=1091412
_ALLERGEN_SEPARATOR_TOKENS = (
    "돼지고기", "닭고기", "쇠고기", "오징어", "고등어", "복숭아", "토마토",
    "계란", "알류", "우유", "메밀", "땅콩", "대두", "호두", "새우", "밀", "잣", "게",
)
_ALLERGEN_TOKEN_RE = re.compile("|".join(re.escape(word) for word in sorted(_ALLERGEN_SEPARATOR_TOKENS, key=len, reverse=True)))
_DIRECT_ALLERGENS = frozenset(_ALLERGEN_SEPARATOR_TOKENS) | {"난류", "달걀", "조개류", "아황산류"}
_DIRECT_SUFFIX = re.compile(r"함\s*유[.。]?\s*$")
_DIRECT_HEADING = re.compile(r"^\s*알레르기\s*(?:유발\s*(?:물질|성분)|정보)\s*[:：]?\s*")
_INDIRECT_OR_NEGATIVE = re.compile(r"혼입|교차오염|같은(?:제조)?시설|제조시설|사용한제품|함유하지|미함유|무함유|불포함|함유할수")


def direct_contains_names(text: str) -> list[str]:
    """Read the top-level names in an affirmative, preselected contains notice."""
    notice = normalize("NFKC", text)
    ending = _DIRECT_SUFFIX.search(notice)
    if ending is None or _INDIRECT_OR_NEGATIVE.search("".join(notice.split())):
        return []
    body = _DIRECT_HEADING.sub("", notice[:ending.start()])
    expected = {"(": ")", "[": "]", "{": "}"}
    closing = set(expected.values())
    stack = []
    surface = []
    for char in body:
        if char in expected:
            stack.append(expected[char])
        elif char in closing:
            if not stack or stack.pop() != char:
                return []
        elif not stack:
            surface.append(char)
    if stack:
        return []
    names = {}
    for field in re.split(r"[,、·/]", "".join(surface)):
        key = "".join(field.split()).strip("•*\"'")
        if key in _DIRECT_ALLERGENS:
            names[key] = None
    return list(names)


def extract_facility_statement(text: str) -> dict[str, Any] | None:
    """Return the first bounded facility statement from raw OCR text.

    Whitespace is ignored for boundary matching, but the returned text remains
    a slice of the original OCR string. A clear opening and ending are both
    required; otherwise no extraction is suggested.
    """

    compact = []
    source_indices = []
    for index, char in enumerate(text):
        if not char.isspace():
            compact.append(char)
            source_indices.append(index)
    joined = "".join(compact)
    for ending in _END.finditer(joined):
        opening_matches = list(_OPENING.finditer(joined, 0, ending.start()))
        if opening_matches:
            start = opening_matches[-1].start()
            if start > 0 and joined[start - 1] in _BULLETS:
                start -= 1
        else:
            bullets = [index for index, char in enumerate(joined[: ending.start()]) if char in _BULLETS]
            if not bullets:
                continue
            start = bullets[-1]
        stop = ending.end()
        if stop < len(joined) and joined[stop] == ".":
            stop += 1
        source_start = source_indices[start]
        source_end = source_indices[stop - 1] + 1
        return {
            "text": text[source_start:source_end],
            "source_start": source_start,
            "source_end": source_end,
            "reason": "explicit_product_or_bullet_opening_and_facility_sentence_end",
        }
    return None


def truncate_at_facility_end(text: str) -> dict[str, Any] | None:
    """Trim text following an explicit facility sentence inside a chosen ROI.

    The caller must already have selected a facility-statement region. This
    keeps the original OCR prefix and only removes a following notice; it does
    not infer missing opening characters or repair misspellings.
    """

    compact = []
    source_indices = []
    for index, char in enumerate(text):
        if not char.isspace():
            compact.append(char)
            source_indices.append(index)
    joined = "".join(compact)
    match = _END.search(joined)
    if match is None:
        return None
    stop = match.end()
    if stop < len(joined) and joined[stop] == ".":
        stop += 1
    source_end = source_indices[stop - 1] + 1
    return {
        "text": text[:source_end],
        "source_start": 0,
        "source_end": source_end,
        "reason": "explicit_facility_sentence_end_in_preselected_region",
    }


def truncate_at_may_contain_end(text: str) -> dict[str, Any] | None:
    """Keep a preselected warning ROI through its printed 혼입 가능성 있음 ending.

    This preserves the raw OCR prefix, including a misspelled heading, and
    removes a following notice only when the explicit ending is present.
    """

    compact = []
    source_indices = []
    for index, char in enumerate(text):
        if not char.isspace():
            compact.append(char)
            source_indices.append(index)
    joined = "".join(compact)
    match = _MAY_CONTAIN_END.search(joined)
    if match is None:
        return None
    stop = match.end()
    if stop < len(joined) and joined[stop] == ".":
        stop += 1
    source_end = source_indices[stop - 1] + 1
    return {
        "text": text[:source_end],
        "source_start": 0,
        "source_end": source_end,
        "reason": "explicit_may_contain_ending_in_preselected_region",
    }


def extract_may_contain_statement(text: str) -> dict[str, Any] | None:
    """Extract an explicit 알류...혼입 가능성 있음 span across OCR line wraps.

    The result is a source-text slice. It removes a preceding storage notice
    and a following complaint notice but never inserts or corrects allergen
    names, bullets, or punctuation.
    """

    compact = []
    source_indices = []
    for index, char in enumerate(text):
        if not char.isspace():
            compact.append(char)
            source_indices.append(index)
    joined = "".join(compact)
    ending = _MAY_CONTAIN_END.search(joined)
    if ending is None:
        return None
    opening = joined.rfind("알류", 0, ending.start())
    if opening < 0:
        return None
    start = opening
    if start > 0 and joined[start - 1] in _BULLETS:
        start -= 1
    else:
        heading = joined.rfind("주의사항", max(0, opening - 10), opening)
        if heading >= 0:
            start = heading
    source_start = source_indices[start]
    source_end = source_indices[ending.end() - 1] + 1
    return {
        "text": text[source_start:source_end],
        "source_start": source_start,
        "source_end": source_end,
        "reason": "explicit_allergen_opening_and_may_contain_ending",
    }


def reorder_split_ingredient_heading(text: str) -> dict[str, Any] | None:
    """Move a standalone 및 함량 line beside a standalone 원재료명 heading.

    Only line order changes. The input OCR string remains available to callers.
    """

    lines = text.splitlines()
    compact = ["".join(char for char in line if not char.isspace()) for line in lines]
    headings = [i for i, value in enumerate(compact) if value == "원재료명"]
    continuations = [i for i, value in enumerate(compact) if value == "및함량"]
    if len(headings) != 1 or len(continuations) != 1:
        return None
    heading, continuation = headings[0], continuations[0]
    if continuation == heading + 1:
        return None
    reordered = lines.copy()
    moved = reordered.pop(continuation)
    reordered.insert(heading + 1 if continuation > heading else heading, moved)
    return {
        "text": "\n".join(reordered),
        "moved_line_from": continuation,
        "moved_line_to": heading + 1 if continuation > heading else heading,
        "reason": "standalone_ingredient_heading_continuation_reading_order",
    }


def suggest_allergen_list_separators(text: str) -> dict[str, Any] | None:
    """Suggest commas between adjacent recognized allergens in a facility list.

    This never changes allergen names or asserts that a missing token is present.
    It requires an explicit product opening or bullet, a 사용한 제품 boundary,
    and a facility sentence ending. The raw OCR must be retained alongside
    the suggested text for visual review.
    """

    compact = []
    source_indices = []
    for index, char in enumerate(text):
        if not char.isspace():
            compact.append(char)
            source_indices.append(index)
    joined = "".join(compact)
    ending = _END.search(joined)
    if ending is None:
        return None
    openings = list(_OPENING.finditer(joined, 0, ending.start()))
    if openings:
        list_start = openings[-1].end()
    else:
        bullets = [index for index, char in enumerate(joined[:ending.start()]) if char in _BULLETS]
        if not bullets:
            return None
        list_start = bullets[-1] + 1
    list_boundary = _USED_PRODUCT.search(joined, list_start, ending.start())
    if list_boundary is None:
        return None
    terms = list(_ALLERGEN_TOKEN_RE.finditer(joined, list_start, list_boundary.start()))
    insertions = []
    for left, right in zip(terms, terms[1:]):
        if left.end() != right.start():
            continue
        source_index = source_indices[left.end() - 1] + 1
        insertions.append({
            "after": left.group(),
            "before": right.group(),
            "source_index": source_index,
        })
    if not insertions:
        return None
    suggested = text
    for entry in reversed(insertions):
        index = entry["source_index"]
        suggested = suggested[:index] + "," + suggested[index:]
    return {
        "text": suggested,
        "insertions": insertions,
        "reason": "adjacent_recognized_allergen_tokens_in_explicit_facility_list",
    }


def suggest_curly_closing_braces(text: str) -> dict[str, Any] | None:
    """Suggest } only where a printed-style { is closed by OCR as ).

    This changes punctuation shape in a suggestion, never ingredient words.
    Other unmatched brackets are left untouched for original-image review.
    """

    matching = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    output = list(text)
    replacements = []
    for index, char in enumerate(text):
        if char in "([{":
            stack.append(char)
        elif char in matching and stack:
            if stack[-1] == matching[char]:
                stack.pop()
            elif char == ")" and stack[-1] == "{":
                output[index] = "}"
                stack.pop()
                replacements.append({"source_index": index, "old": ")", "suggested": "}"})
    if not replacements:
        return None
    return {
        "text": "".join(output),
        "replacements": replacements,
        "reason": "curly_opening_brace_closed_as_round_parenthesis_in_ocr",
    }
