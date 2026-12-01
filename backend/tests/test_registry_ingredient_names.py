"""Verify that reported names remain traceable to C002 and the source OCR."""

import pytest

from app.ocr.registry_names import reported_ingredient_view


def sample():
    ocr = {
        "ocr": {"items": [
            {"id": "i1", "text": "이노시통, 인삼추출물, 우유빛", "bbox": [1, 2, 100, 20]},
            {"id": "a1", "text": "대두(레몬에이드향) 함유", "bbox": [1, 30, 100, 45]},
        ]},
        "ingredient_postprocessing": {"corrected_ingredient_lines": [
            {"id": "i1", "text": "이노시톨, 인삼추출물, 우유빛"},
        ]},
    }
    report = {"C002": {"RESULT": {"CODE": "INFO-000"}, "row": [{
        "PRDLST_REPORT_NO": "12345",
        "PRDLST_NM": "테스트",
        "RAWMTRL_NM": "이노시톨, 인삼추출액, 혼합제제[물,전분], 우유, 대두",
        "RAWMTRL_ORDNO": "3,2,4,5,6",
    }]}}
    return ocr, report


def test_report_name_order_and_package_evidence_stay_separate():
    ocr, report = sample()
    view = reported_ingredient_view(ocr, report, "12345", {"인삼추출물": "인삼추출액"})
    records = view["ingredients"]
    assert [row["name"] for row in records] == ["인삼추출액", "이노시톨", "혼합제제[물,전분]", "우유", "대두"]
    alias, = records[0]["label_alias_evidence"]
    assert alias["match_type"] == "product_specific_alias"
    assert alias["matched_label_spelling"] == "인삼추출물"
    assert alias["source_line_id"] == "i1"
    assert "이노시통" in alias["raw_ocr_text"]
    assert alias["corrected_ocr_text"] == alias["raw_ocr_text"]
    assert not any(row["ocr_evidence"] for row in records)
    assert ocr["ocr"]["items"][1]["text"] == "대두(레몬에이드향) 함유"


def test_raw_field_boundaries_and_generic_aliases_do_not_create_reported_evidence():
    ocr, report = sample()
    ocr["ocr"]["items"][0]["text"] = "원재료명 사탕, 메밀, 새우 육, 혼합제제［물，전분］, 대투플레이크"
    ocr["ingredient_postprocessing"]["corrected_ingredient_lines"][0]["text"] = "땅콩알사탕, 밀, 대두플레이크"
    report["C002"]["row"][0]["RAWMTRL_NM"] = "땅콩알사탕, 밀, 우육, 혼합제제[물,전분], 대두플레이크, 대두"
    rows = reported_ingredient_view(ocr, report, "12345", {"사탕": "땅콩알사탕"})["ingredients"]
    evidence = {row["name"]: row["ocr_evidence"] for row in rows}

    assert [name for name, matches in evidence.items() if matches] == ["혼합제제[물,전분]"]
    assert evidence["혼합제제[물,전분]"][0]["source_line_id"] == "i1"
    assert evidence["혼합제제[물,전분]"][0]["matched_label_spelling"] == "혼합제제［물，전분］"
    alias, = rows[0]["label_alias_evidence"]
    assert alias["matched_label_spelling"] == "사탕"


def test_alias_cannot_be_inferred_for_a_different_report():
    ocr, report = sample()
    with pytest.raises(ValueError, match="confirmed report number"):
        reported_ingredient_view(ocr, report, "99999", {"인삼추출물": "인삼추출액"})


def test_malformed_ingredient_list_and_unregistered_alias_are_rejected():
    ocr, report = sample()
    with pytest.raises(ValueError, match="Unknown reported name"):
        reported_ingredient_view(ocr, report, "12345", {"인삼추출물": "인삼분말"})
    report["C002"]["row"][0]["RAWMTRL_NM"] = "정제수, 혼합제제[설탕, 소금"
    with pytest.raises(ValueError, match="mismatched brackets"):
        reported_ingredient_view(ocr, report, "12345")
