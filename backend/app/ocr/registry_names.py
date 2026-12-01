"""Attach C002 ingredient names and matching OCR evidence for a known product."""

from __future__ import annotations

import re
import unicodedata

from .ingredient_names import split_materials
from .line_join import ingredient_body_start, ingredient_name_spans, is_other_label, normalize_term

_BRACKET = re.compile(r"[()\[\]{}（）［］｛｝]")


def _load_product(payload: dict, report_number: str) -> dict:
    if not report_number.isascii() or not report_number.isdecimal():
        raise ValueError("The report number must contain ASCII digits")
    if not isinstance(payload, dict):
        raise ValueError("Expected a C002 response object or product row")
    if "C002" in payload:
        response = payload["C002"]
        if not isinstance(response, dict) or response.get("RESULT", {}).get("CODE") != "INFO-000":
            raise ValueError("The C002 response has no successful record")
        rows = response.get("row", [])
    else:
        rows = [payload]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("The C002 row list has an unexpected format")
    records = [row for row in rows if str(row.get("PRDLST_REPORT_NO", "")) == report_number]
    if len(records) != 1:
        raise ValueError("Expected one C002 row matching the confirmed report number")
    return records[0]


def _entries(product: dict) -> list[tuple[int | None, str]]:
    material_text = product.get("RAWMTRL_NM")
    if not isinstance(material_text, str):
        raise ValueError("C002 ingredient names must be a string")
    fields = split_materials(material_text)
    if fields is None:
        raise ValueError("C002 ingredient list has mismatched brackets")
    names = [value.strip() for value in fields if value.strip()]
    if not names:
        raise ValueError("C002 ingredient list is empty")
    order = [value.strip() for value in str(product.get("RAWMTRL_ORDNO", "")).split(",")]
    if len(order) == len(names) and all(number.isascii() and number.isdecimal() for number in order):
        return sorted(zip(map(int, order), names, strict=True), key=lambda row: row[0])
    return [(None, name) for name in names]


def _spelling(text: str) -> str:
    if _BRACKET.search(text):
        return "".join(unicodedata.normalize("NFKC", text).casefold().split())
    return normalize_term(text)


def _line_spellings(text: str) -> dict[str, str]:
    spellings = {_spelling(name): name for name, _, _ in ingredient_name_spans(text)}
    body = text[ingredient_body_start(text):]
    start = 0
    for name in split_materials(body.replace("，", ",")) or []:
        stop = start + len(name)
        if _BRACKET.search(name):
            spellings[_spelling(name)] = body[start:stop].strip()
        start = stop + 1
    return spellings


def reported_ingredient_view(
    ocr_result: dict, c002_payload: dict, report_number: str, aliases: dict[str, str] | None = None,
) -> dict:
    """Use the confirmed C002 row for names and retain optional image evidence."""
    product = _load_product(c002_payload, report_number)
    entries = _entries(product)
    names = {name for _, name in entries}
    alias_spellings: dict[str, list[str]] = {name: [] for name in names}
    available_spellings = {_spelling(name): name for name in names}
    for label, reported in (aliases or {}).items():
        spelling = _spelling(label)
        if not spelling or reported not in names:
            raise ValueError(f"Unknown reported name or empty package alias: {label}={reported}")
        existing = available_spellings.get(spelling)
        if existing and existing != reported:
            raise ValueError(f"Package alias maps to two reported names: {label}")
        if existing is None:
            alias_spellings[reported].append(spelling)
            available_spellings[spelling] = reported

    selected_ids = {line["id"] for line in ocr_result["ingredient_postprocessing"]["corrected_ingredient_lines"]}
    evidence: dict[str, list[dict]] = {}
    for line in ocr_result["ocr"]["items"]:
        raw = line["text"]
        if line["id"] not in selected_ids or is_other_label(raw):
            continue
        for key, spelling in _line_spellings(raw).items():
            if key in available_spellings:
                evidence.setdefault(key, []).append({
                    "matched_label_spelling": spelling, "source_line_id": line["id"],
                    "bbox": line["bbox"], "raw_ocr_text": raw, "corrected_ocr_text": raw,
                })
    return {
        "source": "food_safety_korea_c002",
        "report_number": report_number,
        "product_name": product.get("PRDLST_NM"),
        "record_change_date": product.get("CHNG_DT"),
        "ingredients": [
            {
                "name": name, "reported_order": number,
                "ocr_evidence": [
                    {**entry, "match_type": "reported_spelling"}
                    for entry in evidence.get(_spelling(name), [])
                ],
                "label_alias_evidence": [
                    {**entry, "match_type": "product_specific_alias"}
                    for alias in alias_spellings[name] for entry in evidence.get(alias, [])
                ],
            }
            for number, name in entries
        ],
    }
