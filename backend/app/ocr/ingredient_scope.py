"""Locate ingredient rows and the neighboring contains notice from full-photo OCR."""

from __future__ import annotations

from functools import lru_cache
import re
from statistics import median

from .bbox_retry import Box
from .ingredient_correction import IngredientVocabulary
from .line_join import ingredient_name_spans, is_other_label, normalize_term
from .recognition import REVIEW_THRESHOLD
from .section_parse import direct_contains_names

_HEADING = re.compile(r"(?:원재료명|원료명|재료명|원재료및함량)(?:및함량)?")
_METADATA = re.compile(
    r"^(?:포장재|내포지|제품명|품목보고번호|풍보고번호|유통전문판매원|제조원|소재지|업소명|식품유형|"
    r"소비기한|유통기한|별도표기일|후면표기일|내용량|총내용량|영양정보|영양성분|주의사항|"
    r"(?:이|본)?제품은|고객상담|부정불량)|사용한제품|식품의형|특정성분함량|주.{1,12}공장$"
)
_HANGUL = re.compile(r"[가-힣]")
_ALLERGEN_GLYPH = re.compile(r"우유|대두|계란|달걀|땅콩|쇠고기|새우|밀")
_CONTAINS_END = re.compile(r"(?:함|음|영|합|암|햄)유[.]?$")


def _height(row: dict) -> int:
    return max(1, row["bbox"][3] - row["bbox"][1])


def _y(row: dict) -> float:
    return (row["bbox"][1] + row["bbox"][3]) / 2


def _same_column(row: dict, base: dict) -> bool:
    x0, _, x1, _ = row["bbox"]
    left, _, right, _ = base["bbox"]
    width = min(x1 - x0, right - left)
    return width > 0 and min(x1, right) - max(x0, left) >= 0.55 * width


def _union(rows: list[dict], width: int, height: int, pad: int = 0) -> Box:
    return (max(0, min(row["bbox"][0] for row in rows) - pad),
            max(0, min(row["bbox"][1] for row in rows) - pad),
            min(width, max(row["bbox"][2] for row in rows) + pad),
            min(height, max(row["bbox"][3] for row in rows) + pad))


def _body_row(row: dict) -> bool:
    compact = normalize_term(row["text"])
    if is_other_label(row["text"]) or _METADATA.search(compact):
        return False
    return len(_HANGUL.findall(compact)) >= 2 and not _possible_contains(row)


def _possible_contains(row: dict) -> bool:
    text = row["text"]
    if direct_contains_names(text):
        return True
    compact = normalize_term(text)
    if len(compact) > 25 or _METADATA.search(compact) or re.search(r"시설|혼입|사용한", compact):
        return False
    short = "".join(text.split()).rstrip(".")
    if short.endswith(")유") and direct_contains_names(short[:-1] + "함유"):
        return True
    return bool(_CONTAINS_END.search(short) and _ALLERGEN_GLYPH.search(short))


def _strong_row(row: dict, matches: int) -> bool:
    return _body_row(row) and (matches >= 2 or (
        matches >= 1 and sum(row["text"].count(mark) for mark in ",([{") >= 2
    ))


def _walk(seed: dict, rows: list[dict], hits, backward: bool) -> list[dict]:
    seed_width = seed["bbox"][2] - seed["bbox"][0]
    nearby = [row for row in rows if _same_column(row, seed) and _body_row(row)
              and abs(_y(row) - _y(seed)) <= 3.5 * _height(seed)
              and row["bbox"][2] - row["bbox"][0] <= 2 * seed_width]
    reference = max(nearby or [seed], key=lambda row: row["bbox"][2] - row["bbox"][0])
    column = sorted((row for row in rows if row is not seed and _same_column(row, reference)),
                    key=_y)
    typical = median([_height(row) for row in column if abs(_y(row) - _y(seed)) <= 7 * _height(seed)]
                     or [_height(seed)])
    collected = [seed]
    if backward:
        previous = seed
        for row in reversed(column):
            if _y(row) >= _y(seed):
                continue
            list_fragment = _body_row(row) and "," in row["text"] and "산" in row["text"]
            if _y(previous) - _y(row) > 2.0 * typical or not (_strong_row(row, hits(row["text"])) or list_fragment):
                break
            collected.append(row)
            previous = row
    previous = seed
    stop = None
    for row in column:
        if _y(row) < _y(seed):
            continue
        if stop is not None and _y(row) > stop:
            break
        if _y(row) - _y(previous) > 3.4 * typical:
            break
        if _possible_contains(row) or _METADATA.search(normalize_term(row["text"])) or is_other_label(row["text"]):
            if _y(row) > _y(seed) + 0.45 * typical:
                stop = _y(row) + 0.45 * typical
            continue
        if _body_row(row):
            collected.append(row)
            previous = row
    return sorted(collected, key=lambda row: (_y(row), row["bbox"][0]))


def _seed(heading: dict, match: re.Match, rows: list[dict], hits) -> tuple[dict, bool] | None:
    if len(normalize_term(heading["text"])[match.end():]) >= 3:
        return heading, False
    right = heading["bbox"][2]
    h = _height(heading)
    adjacent = [row for row in rows if row is not heading and
                right - 0.30 * h <= row["bbox"][0] <= right + 1.9 * h
                and abs(_y(row) - _y(heading)) <= max(h, _height(row))
                and row["bbox"][2] - row["bbox"][0] >= 1.7 * h and _body_row(row)]
    if adjacent:
        return min(adjacent, key=lambda row: (abs(_y(row) - _y(heading)), -hits(row["text"]))), True
    below = [row for row in rows if 0 < _y(row) - _y(heading) <= 4 * h
             and _same_column(row, heading) and _body_row(row)]
    if below:
        return min(below, key=_y), False
    return None


def _direct_notice(rows: list[dict], body: list[dict], width: int, height: int) -> dict | None:
    last = max(body, key=_y)
    reference = max(body, key=lambda row: row["bbox"][2] - row["bbox"][0])
    typical_height = median(_height(row) for row in body)
    possible = []
    for row in rows:
        if not _same_column(row, reference) or not -typical_height <= _y(row) - _y(last) <= 4.5 * typical_height:
            continue
        text = row["text"]
        sources = [row]
        names = direct_contains_names(text)
        if not names and normalize_term(text) == "함유":
            peers = [peer for peer in rows if peer is not row and
                     -0.35 * typical_height <= row["bbox"][0] - peer["bbox"][2] <= typical_height
                     and abs(_y(row) - _y(peer)) <= 0.55 * typical_height]
            if peers:
                peer = max(peers, key=lambda item: item["bbox"][2])
                text = f"{peer['text']} {text}"
                names = direct_contains_names(text)
                sources.insert(0, peer)
        if names or _possible_contains(row):
            confirmed = bool(names) and all(item["confidence"] >= REVIEW_THRESHOLD for item in sources)
            possible.append({
                "text": text, "source_line_ids": [item["id"] for item in sources],
                "bbox": _union(sources, width, height), "status": "ocr_text" if confirmed else "needs_confirmation",
                "confidence": min(item["confidence"] for item in sources),
            })
    return max(possible, key=lambda item: (item["status"] == "ocr_text", item["confidence"]), default=None)


def locate_ingredient_scope(ocr: dict, vocabulary: IngredientVocabulary) -> dict | None:
    """Find a heading-linked ingredient block or a coherent list of ingredient rows."""
    rows = [item for item in ocr["items"] if item["bbox"][2] > item["bbox"][0] and item["bbox"][3] > item["bbox"][1]]

    @lru_cache(maxsize=512)
    def hits(text: str) -> int:
        return sum(vocabulary.exact(normalize_term(name)) is not None for name, _, _ in ingredient_name_spans(text))

    blocks = []
    for heading in rows:
        compact = normalize_term(heading["text"])
        match = _HEADING.match(compact)
        if not match:
            continue
        choice = _seed(heading, match, rows, hits)
        if choice is None:
            continue
        seed, backward = choice
        selected = _walk(seed, [row for row in rows if row is not heading or row is seed], hits, backward)
        if sum(hits(row["text"]) for row in selected):
            blocks.append((selected, heading["id"]))
    if not blocks:
        for row in rows:
            if _strong_row(row, hits(row["text"])):
                block = _walk(row, rows, hits, True)
                if sum(_strong_row(item, hits(item["text"])) for item in block) >= 3:
                    blocks.append((block, None))
    if not blocks:
        return None

    selected, heading_id = max(blocks, key=lambda pair: sum(hits(row["text"]) for row in pair[0]))
    width, height = ocr["image_width"], ocr["image_height"]
    pad = round(0.45 * median(_height(row) for row in selected))
    region = _union(selected, width, height, pad)
    direct = _direct_notice(rows, selected, width, height)
    direct_ids = set(direct["source_line_ids"]) if direct else set()
    return {
        "method": "heading_and_column" if heading_id else "ingredient_list_density",
        "heading_line_id": heading_id,
        "ingredient_region_bbox": region,
        "ingredient_line_ids": [row["id"] for row in selected if row["id"] not in direct_ids],
        "direct_contains": direct,
    }
