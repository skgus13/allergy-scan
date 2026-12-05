"""Check ingredient matching decisions and source evidence."""

from copy import deepcopy
from hashlib import sha256
import sqlite3

import cv2
import numpy as np
import pytest

from app.ocr import ingredient_correction
from app.ocr.analysis_output import IngredientTextNotFound, build_analysis_response
from app.ocr.auto_ingredients import run_auto_ingredient_ocr
from app.ocr.ingredient_scope import locate_ingredient_scope
from app.ocr.ingredient_correction import (
    IngredientVocabulary,
    correct_ingredient_ocr,
    retry_unmatched_ingredients,
)
from app.ocr.line_join import normalize_term


@pytest.fixture
def vocabulary(tmp_path):
    path = tmp_path / "ingredients.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE terms(term_key TEXT PRIMARY KEY, display_name TEXT, product_count INTEGER);
        CREATE TABLE term_variants(signature TEXT, term_key TEXT, PRIMARY KEY(signature, term_key));
        CREATE TABLE term_examples(term_key TEXT PRIMARY KEY, report_number TEXT, raw_ingredient_entry TEXT);
    """)
    names = [
        "무즙분말", "콩발효추출물분말", "향미증진제", "포도당", "가감분말", "가갈분말",
        "폴리글리세린지방산에스테르", "정제우지", "탄산칼슘",
        "식용색소황색제4호", "식용색소황색제5호", "식용색호황색제", "감초추출물",
        "경화우지", "식물성경화유지", "경화유", "대두경화유", "전분", "밀전분",
        "땅콩알사탕", "땅콩페이스트", "대두플레이크", "대두",
        "테르", "클리세린에스테르", "아", "아라비아검", "골", "우사골추출물", "밀",
        "수크랄로스", "차추출물", "카페인", "아세설팜칼륨", "구연산삼나트륨", "마", "마가린", "이노시톨",
    ]
    for name in names:
        key = normalize_term(name)
        signatures = {key[:i] + key[i + 1:] for i in range(len(key))}
        db.execute("INSERT INTO terms VALUES (?, ?, ?)", (key, name, 12))
        db.execute("INSERT INTO term_examples VALUES (?, ?, ?)", (key, "12345", name))
        db.executemany("INSERT INTO term_variants VALUES (?, ?)", [(value, key) for value in signatures])
    db.commit()
    db.close()
    with IngredientVocabulary(path) as reopened:
        yield reopened


def source(lines):
    return {
        "coordinate_space": "exif_transposed_original", "image_width": 240, "image_height": 240,
        "items": [
            {"id": str(i), "text": line, "bbox": [10, y, 220, y + 20], "confidence": 0.95}
            for i, (line, y) in enumerate(lines, 1)
        ],
    }


def retry_reading(scale, text, bbox, *, line_id="1", confidence=0.91, clipped=False, zoom=None):
    identifier = f"{line_id}-retry-{scale}"
    row_id = f"{identifier}-row"
    actual_zoom = zoom if zoom is not None else scale
    return {
        "id": identifier,
        "source_line_id": line_id,
        "requested_scale": scale,
        "effective_scale": [actual_zoom, actual_zoom],
        "aligned_items": [{"id": row_id, "text": text, "bbox": bbox, "confidence": confidence}],
        "clipped_item_ids": [row_id] if clipped else [],
    }


def test_ingredient_corrections_preserve_numbers_raw_ocr_and_other_sections(vocabulary):
    original = source([
        ("중발효추출물분말, 포도당, 무습분말, 항미증진제2세이", 10),
        ("같은 제조시설에서 무습분말을 사용합니다", 40),
        ("무습분말", 150),
    ])
    snapshot = deepcopy(original)
    result = correct_ingredient_ocr(original, vocabulary, (0, 0, 240, 110))
    data = result["ingredient_postprocessing"]

    assert result["ocr"] == snapshot == original
    line, = data["corrected_ingredient_lines"]
    assert line["text"] == original["items"][0]["text"]
    entries = {entry["raw_text"]: entry for entry in data["corrections_and_suggestions"]}
    assert entries["중발효추출물분말"]["status"] == "needs_confirmation"
    assert entries["중발효추출물분말"]["candidates"][0]["term_key"] == "콩발효추출물분말"
    assert all(entry["status"] == "needs_confirmation" for entry in entries.values())
    assert entries["무습분말"]["candidates"][0]["example_report_number"] == "12345"
    assert entries["항미증진제"]["candidates"][0]["jamo_substitutions"] == 1
    assert entries["무습분말"]["source_bboxes"] == [[10, 10, 220, 30]]
    for raw, entry in entries.items():
        start, stop = entry["source_char_spans"][0]
        assert original["items"][0]["text"][start:stop] == raw
    assert {item["term_key"] for item in data["matched_ingredient_terms"]} == {"포도당"}


def test_representative_names_are_exact_and_related_names_are_search_only(vocabulary):
    raw = "원재료명 및 함량： 경화 유지{식물성 경화 유지}, 전분, 경화유, 땅콩 페이스트, 이스트, 사탕, 대투플레이크"
    label = "대두 함유"
    original = source([(raw, 10), (label, 35)])
    post = correct_ingredient_ocr(original, vocabulary, (0, 0, 240, 70))["ingredient_postprocessing"]

    assert original["items"][1]["text"] == label
    assert [line["text"] for line in post["corrected_ingredient_lines"]] == [raw]
    exact = {row["term_key"]: row for row in post["matched_ingredient_terms"]}
    assert set(exact) == {"경화유지", "식물성경화유지", "전분", "경화유", "땅콩페이스트", "이스트"}
    start, stop = exact["경화유지"]["source_char_spans"][0]
    assert raw[start:stop] == "경화 유지"
    assert exact["경화유지"]["vocabulary_source"] == "verified_spelling"
    assert exact["경화유지"]["example_report_number"] is None
    assert exact["식물성경화유지"]["example_report_number"] == "12345"
    assert {row["term_key"]: row["status"] for row in post["related_search_terms"]} == {
        "경화유지": "search_only", "이스트": "search_only",
    }
    assert "식물성경화유지" in post["related_search_terms"][0]["related_names"]
    assert {row["raw_text"] for row in post["unmatched_ingredient_spans"]} == {"사탕", "대투플레이크"}
    suggestion, = post["corrections_and_suggestions"]
    assert suggestion["candidates"][0]["term_key"] == "대두플레이크"
    assert suggestion["status"] == "needs_confirmation"

    compounds = "볶음 녹차, 땅콩 페이스트"
    post = correct_ingredient_ocr(source([(compounds, 10)]), vocabulary, (0, 0, 240, 35))["ingredient_postprocessing"]
    assert [row["term_key"] for row in post["matched_ingredient_terms"]] == ["땅콩페이스트"]
    assert post["related_search_terms"] == []


def test_analysis_response_exports_only_accepted_vocabulary_names(vocabulary):
    rows = source([
        ("원재료명 경화 유지, 포도당, 포도당, 대투플레이크, 사탕", 10),
        ("감초추출물", 40),
        ("정제우지, 전분", 70),
        ("대두 함유", 100),
    ])
    rows["items"][1].update(confidence=0.76, refinement_status="needs_confirmation")
    rows["items"][2].update(confidence=0.76, refinement_status="confirmed_by_retry", confirmed_retry_confidence=0.92)
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 125))
    result["reported_ingredients"] = {"ingredients": [{"name": "땅콩알사탕"}]}
    result["sections"] = {
        "ingredients": {"text": rows["items"][0]["text"]},
        "direct_contains": {"text": rows["items"][-1]["text"]},
    }
    snapshot = deepcopy(result)

    response = build_analysis_response(result, vocabulary, request_id="photo-1")

    assert result == snapshot
    assert set(response) == {"requestId", "ocrText", "ingredients", "detected", "verdict", "crossCheck", "confidence"}
    assert response["requestId"] == "photo-1"
    assert response["ingredients"] == ["경화유지", "포도당", "정제우지", "전분"]
    assert response["ocrText"] == rows["items"][0]["text"] + "\n\n대두 함유"
    assert response["detected"] == []
    assert response["verdict"] == "UNCERTAIN"
    assert response["crossCheck"] == {"used": False, "provider": None, "agrees": None}
    assert response["confidence"] == 0.935


def test_analysis_response_keeps_unverified_wraps_and_cut_fragments_out_of_ingredients(vocabulary):
    rows = source([("경화유", 10), ("지, 포도당, 무즙분말", 32)])
    rows["text"] = "\n".join(row["text"] for row in rows["items"])
    result = correct_ingredient_ocr(
        rows, vocabulary, (0, 0, 240, 64), incomplete_line_ends={"2": (False, True)},
    )

    response = build_analysis_response(result, vocabulary)

    assert response["ingredients"] == ["포도당"]
    assert response["ocrText"] == rows["text"]


def test_analysis_response_keeps_fragments_out_even_when_registered(vocabulary):
    rows = source([
        ("정제우지, 글리세린에스", 10),
        ("테르, 밀, 아", 32),
        ("|라비아검, 우사", 54),
        ("골·호주산, 포도당", 76),
    ])
    rows["text"] = "\n".join(row["text"] for row in rows["items"])
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 100))

    response = build_analysis_response(result, vocabulary)

    assert response["ingredients"] == ["정제우지", "밀", "포도당"]
    assert response["ocrText"] == rows["text"]


def test_analysis_response_returns_text_not_found_for_unaccepted_names(vocabulary):
    rows = source([("대투플레이크", 10), ("대두 함유", 40)])
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 70))

    with pytest.raises(IngredientTextNotFound) as error:
        build_analysis_response(result, vocabulary)

    assert error.value.status_code == 422
    assert error.value.as_response()["code"] == "TEXT_NOT_FOUND"


def test_analysis_response_accepts_completed_team_analysis(vocabulary):
    rows = source([("대두플레이크", 10)])
    rows["text"] = rows["items"][0]["text"]
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 60))
    detection = {"allergen": "대두", "matchedText": "대두플레이크", "source": "ocr", "userAllergic": True}
    cross_check = {"used": True, "provider": "C002", "agrees": False}

    response = build_analysis_response(
        result, vocabulary, detected=[detection], verdict="DANGER", cross_check=cross_check,
    )

    assert response["detected"] == [detection]
    assert response["verdict"] == "DANGER"
    assert response["crossCheck"] == cross_check


def test_analysis_response_exposes_confirmed_direct_contains_as_label_evidence(vocabulary):
    rows = source([("포도당", 10)])
    rows["text"] = "포도당"
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 45))
    text = "대두(레몬에이드향) 함유"
    result["sections"] = {
        "ingredients": {"text": "포도당"},
        "direct_contains": {"text": text, "status": "visual_confirmation"},
        "cross_contact": {"text": "밀을 사용한 제품과 같은 시설에서 제조하고 있습니다."},
    }

    response = build_analysis_response(result, vocabulary)
    assert response["ingredients"] == ["포도당"]
    assert response["detected"] == [
        {"allergen": "대두", "matchedText": text, "source": "label_notice", "userAllergic": False},
    ]
    assert response["verdict"] == "UNCERTAIN"
    selected = build_analysis_response(result, vocabulary, user_allergens=["대두"], detected=response["detected"])
    assert selected["detected"] == [{**response["detected"][0], "userAllergic": True}]


def test_auto_focus_uses_detected_words_and_protects_the_contains_band(vocabulary, monkeypatch):
    import app.ocr.focused_retry as focused_retry

    rows = source([("원재료명 포도당,이노시통,정제우지", 10), ("대두 함유", 40), ("포장재질", 70)])
    rows["text"] = "\n".join(line["text"] for line in rows["items"])
    ok, png = cv2.imencode(".png", np.full((240, 240, 3), 220, dtype=np.uint8))
    assert ok
    image_bytes = png.tobytes()
    rows["input_sha256"] = sha256(image_bytes).hexdigest()
    calls = []

    def read(prepared):
        width = prepared.image_bgr.shape[1]
        original_box = prepared.preprocessing["window_bbox_original"]
        align = original_box[2] - original_box[0] >= 200
        text = rows["items"][0]["text"] if align else "이노시톨"
        calls.append((align, original_box))
        return {"text": text, "confidence": 0.93,
                "character_centers": [(i + 0.5) * width / len(text) for i in range(len(text))]}

    monkeypatch.setattr(focused_retry, "recognize_positioned_row", read)
    result = run_auto_ingredient_ocr(image_bytes, vocabulary, initial_ocr=rows,
                                     label_retry={"attempts": []}, max_focused_calls=3)
    response = build_analysis_response(result, vocabulary)

    assert result["scope"]["ingredient_line_ids"] == ["1"]
    assert any("이노시통" == item["target_text"] and item["position_method"] == "ctc"
               for item in result["focused_retry"]["windows"])
    assert response["ingredients"] == ["포도당", "이노시톨", "정제우지"]
    assert [record["allergen"] for record in response["detected"]] == ["대두"]
    assert len(calls) == 3
    assert all(crop[1] < 40 for _, crop in calls)


def test_auto_scope_requires_an_ingredient_block(vocabulary):
    ocr = source([("대두,밀,우유 함유", 10), ("이 제품은 밀을 사용한 제품과", 36),
                  ("같은 제조시설에서 제조하고 있습니다.", 60)])

    assert locate_ingredient_scope(ocr, vocabulary) is None


def test_auto_focus_keeps_likely_line_fragments_out_of_consensus():
    from app.ocr.focused_retry import _decoded_items
    from app.ocr.preprocessing import PreparedImage

    prepared = PreparedImage(np.zeros((36, 120, 3), dtype=np.uint8), 180, 60, np.eye(3), {})
    for word, target, expected_cut in (("김추출물", "티추출물", True), ("이노시톨", "이노시통", False)):
        reading = {"text": word, "confidence": 0.95, "character_centers": [15, 43, 71, 99]}
        items, cut = _decoded_items(reading, prepared, "retry_001", target, possible_row_wrap=True)
        assert len(items) == 1
        assert (items[0]["id"] in cut) is expected_cut


def test_analysis_response_combines_focused_word_reads_with_sliding_evidence(vocabulary):
    rows = source([("아세설팔감룸", 10)])
    rows["text"] = rows["items"][0]["text"]
    rows["items"][0]["confidence"] = 0.63
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 45))
    result["label_retry"] = {"attempts": [
        retry_reading(2, "아세설팜칼륨", [10, 10, 220, 30], confidence=0.75),
    ]}
    result["focused_retry"] = {"attempts": [
        retry_reading(scale, "아세설팔칼륨", [10, 10, 220, 30], confidence=0.90) for scale in (3, 4)
    ]}
    assert build_analysis_response(result, vocabulary)["ingredients"] == ["아세설팜칼륨"]


def test_analysis_response_recovers_readable_words_inside_a_clipped_row(vocabulary):
    rows = source([("감초추출물,수크랄로스,차추출물,정제우지", 10), ("전분,카페인,포도당", 40)])
    rows["text"] = "\n".join(row["text"] for row in rows["items"])
    for row in rows["items"]:
        row.update(confidence=0.65, refinement_status="needs_confirmation")
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 70))
    rows["label_retry"] = {"attempts": [
        retry_reading(scale, row["text"], row["bbox"], line_id=row["id"], clipped=True)
        for scale in (2, 3, 4) for row in rows["items"]
    ]}

    response = build_analysis_response(result, vocabulary)

    assert response["ingredients"] == ["수크랄로스", "차추출물", "카페인"]
    assert response["ocrText"] == rows["text"]


def test_analysis_response_combines_different_readings_with_zoom_weight(vocabulary):
    rows = source([("아세설팔감룸,구연산삼나트릉,포도당", 10)])
    rows["text"] = rows["items"][0]["text"]
    rows["items"][0]["confidence"] = 0.65
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 45))
    result["ingredient_retry"] = {"attempts": [
        retry_reading(2, "아세설잠칼륨,구연산삼나트름,포도당", [10, 10, 220, 30], confidence=0.92),
        retry_reading(3, "아세설팔칼륨,구연산삼나트룸,포도당", [10, 10, 220, 30], confidence=0.90),
        retry_reading(4, "아세설팝칼륨,구연산삼나트럼,포도당", [10, 10, 220, 30], confidence=0.91),
    ]}
    evidence = []

    response = build_analysis_response(result, vocabulary, retry_evidence=evidence)

    assert response["ingredients"] == ["아세설팜칼륨", "포도당"]
    fused = next(item for item in evidence if item["candidates"][0]["term_key"] == "아세설팜칼륨")
    assert fused["status"] == "accepted"
    assert fused["candidates"][0]["exact_count"] == 0
    assert fused["candidates"][0]["score"] == pytest.approx(0.60 * (0.92 + 1.12 * 0.90 + 1.24 * 0.91))
    assert any(item["status"] == "needs_confirmation" and item["candidates"][0]["term_key"] == "구연산삼나트륨"
               for item in evidence)


def test_analysis_response_requires_independent_sizes_at_the_same_position(vocabulary):
    rows = source([("차축출물,포도당", 10)])
    rows["text"] = rows["items"][0]["text"]
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 45))
    result["label_retry"] = {"attempts": [
        retry_reading(2, "차추출물", [15, 10, 70, 30]),
        retry_reading(3, "차추출물", [140, 10, 195, 30]),
    ]}
    result["ingredient_retry"] = {"attempts": [
        retry_reading(4, "차추출물", [15, 10, 70, 30], zoom=2),
    ]}

    assert build_analysis_response(result, vocabulary)["ingredients"] == ["포도당"]


def test_analysis_response_leaves_a_short_fragment_and_a_single_specific_guess_out(vocabulary):
    rows = source([("마가린,전분", 10)])
    rows["text"] = rows["items"][0]["text"]
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 45))
    result["ingredient_retry"] = {"attempts": [
        retry_reading(2, "마", [12, 10, 48, 30]),
        retry_reading(3, "마", [12, 10, 48, 30]),
        retry_reading(4, "밀전분", [139, 10, 220, 30]),
    ]}

    assert build_analysis_response(result, vocabulary)["ingredients"] == ["마가린", "전분"]


def test_analysis_response_does_not_extend_retry_words_into_a_protected_band(vocabulary):
    rows = source([("차축출물,대두", 10)])
    row = rows["items"][0]
    row["confidence"] = 0.65
    rows["text"] = row["text"]
    result = correct_ingredient_ocr(rows, vocabulary, (0, 0, 240, 45), exclude_regions=((150, 5, 230, 40),))
    result["label_retry"] = {"attempts": [retry_reading(scale, "차추출물,대두", row["bbox"]) for scale in (2, 3)]}

    assert build_analysis_response(result, vocabulary)["ingredients"] == ["차추출물"]


def test_tie_stays_unapplied_and_exact_words_are_preserved(vocabulary):
    ocr = source([("가간분말, 정제우지", 10)])
    data = correct_ingredient_ocr(ocr, vocabulary, (0, 0, 240, 60))["ingredient_postprocessing"]

    assert data["corrected_ingredient_lines"][0]["text"] == "가간분말, 정제우지"
    ambiguous, = data["corrections_and_suggestions"]
    assert ambiguous["tied_candidate_count"] == 2
    assert ambiguous["status"] == "needs_confirmation"
    assert data["matched_ingredient_terms"][0]["term_key"] == "정제우지"


def test_two_line_term_retains_both_boxes(vocabulary):
    ocr = source([("폴리글리세린지방산에", 10), ("스테르, 포도당", 32)])
    data = correct_ingredient_ocr(ocr, vocabulary, (0, 0, 240, 64))["ingredient_postprocessing"]
    suggestion, = data["corrections_and_suggestions"]

    assert suggestion["reason"] == "registered_term_across_adjacent_lines"
    assert suggestion["status"] == "needs_confirmation"
    assert suggestion["source_line_ids"] == ["1", "2"]
    assert suggestion["source_bboxes"] == [[10, 10, 220, 30], [10, 32, 220, 52]]


def test_explicit_exclusion_protects_a_misread_contains_band(vocabulary):
    ocr = source([("무습분말", 10), ("무습분말 유", 35)])
    data = correct_ingredient_ocr(ocr, vocabulary, (0, 0, 240, 70),
                                  exclude_regions=((100, 35, 200, 55),))

    assert data["ocr"]["items"][1]["text"] == "무습분말 유"
    assert [line["id"] for line in data["ingredient_postprocessing"]["corrected_ingredient_lines"]] == ["1"]


def test_retry_uses_unknown_boxes_and_deduplicates_window_evidence(vocabulary, monkeypatch):
    photo = b"original photograph"
    ocr = source([("덜읽힌문구, 포도당", 60), ("포도당", 81), ("대두 함유", 108)])
    ocr["input_sha256"] = sha256(photo).hexdigest()
    initial = correct_ingredient_ocr(ocr, vocabulary, (0, 40, 240, 135), exclude_regions=((0, 108, 240, 135),))
    snapshot = deepcopy(initial)
    monkeypatch.setattr(ingredient_correction, "_decode_image", lambda _: np.zeros((240, 240, 3), dtype=np.uint8))

    def fake_recognize(prepared, digest):
        assert digest == ocr["input_sha256"]
        x0, y0, x1, y1 = prepared.preprocessing["window_bbox_original"]
        cx = (x0 + x1) // 2
        assert y1 < 108
        return {
            "coordinate_space": ocr["coordinate_space"], "image_width": 240, "image_height": 240,
            "items": [
                {"id": "good", "text": "무즙분말, 포도당", "bbox": [cx - 5, 62, cx + 5, 76]},
                {"id": "neighbor", "text": "콩발효추출물분말", "bbox": [cx - 5, 81, cx + 5, 86]},
            ],
        }

    monkeypatch.setattr(ingredient_correction, "recognize_prepared", fake_recognize)
    retry = retry_unmatched_ingredients(photo, initial, vocabulary, max_windows=2)
    assert initial == snapshot
    assert [row["id"] for row in retry["target_lines"]] == ["1"]
    assert len(retry["attempts"]) == 2
    item, = retry["new_term_candidates"]
    assert item["name"] == "무즙분말"
    assert item["status"] == "needs_confirmation"
    assert len(item["evidence"]) == 2
    assert all(evidence["first_pass_line_id"] == "1" for evidence in item["evidence"])
    assert {line["text"] for attempt in retry["attempts"] for line in attempt["aligned_items"]} == {"무즙분말, 포도당"}


def test_retry_rejects_different_photograph(vocabulary):
    ocr = source([("덜읽힌문구", 10)])
    ocr["input_sha256"] = sha256(b"first image").hexdigest()
    result = correct_ingredient_ocr(ocr, vocabulary, (0, 0, 240, 60))
    with pytest.raises(ValueError, match="original image"):
        retry_unmatched_ingredients(b"different image", result, vocabulary)


@pytest.mark.parametrize("legacy", [False, True])
def test_progressive_retry_continues_when_only_the_already_matched_term_is_read(vocabulary, monkeypatch, legacy):
    photo = b"ingredient strip"
    ocr = source([("덜읽힌문구, 포도당", 60)])
    ocr["items"][0]["bbox"] = [20, 60, 95, 80]
    ocr["input_sha256"] = sha256(photo).hexdigest()
    initial = correct_ingredient_ocr(ocr, vocabulary, (0, 40, 120, 95))
    if legacy:
        post = initial["ingredient_postprocessing"]
        post.pop("unmatched_ingredient_spans")
        post["corrected_ingredient_lines"][0]["text"] = "무즙분말, 포도당"
        post["matched_ingredient_terms"].append({
            "term_key": "무즙분말", "match_type": "corrected", "source_line_ids": ["1"],
        })
    monkeypatch.setattr(ingredient_correction, "_decode_image", lambda _: np.zeros((240, 240, 3), dtype=np.uint8))
    reads = iter(["포도당", "포도당", "무즙분말, 포도당"])

    def fake_recognize(prepared, digest):
        return {**ocr, "items": [{"id": "reread", "text": next(reads), "bbox": [21, 61, 93, 79], "confidence": .94}]}

    monkeypatch.setattr(ingredient_correction, "recognize_prepared", fake_recognize)
    retry = retry_unmatched_ingredients(photo, initial, vocabulary)

    assert [a["requested_scale"] for a in retry["attempts"]] == [2.0, 3.0, 4.0]
    assert [w["stop_reason"] for w in retry["windows"]] == ["max_iterations"]
    assert [c["term_key"] for c in retry["new_term_candidates"]] == ["무즙분말"]
    assert retry["new_term_candidates"][0]["evidence"][0]["iteration"] == 3


def test_cut_fragments_are_not_promoted_to_ingredients(vocabulary):
    ocr = source([("텐산칼슘, 포도당, 무습분말", 10)])
    data = correct_ingredient_ocr(ocr, vocabulary, (0, 0, 240, 60),
                                  incomplete_line_ends={"1": (True, True)})["ingredient_postprocessing"]
    assert [x["raw_text"] for x in data["clipped_fragments"]] == ["텐산칼슘", "무습분말"]
    assert [entry["term_key"] for entry in data["matched_ingredient_terms"]] == ["포도당"]
    assert data["corrected_ingredient_lines"][0]["text"] == "텐산칼슘, 포도당, 무습분말"


def test_numbered_color_term_preserves_the_printed_number_and_the_complete_phrase(vocabulary):
    text = "포도당, 식용색소황색제 4 호착색료식용색소황색제 5 회작책리, 식용색소황색제"
    post = correct_ingredient_ocr(source([(text, 10)]), vocabulary,
                                  (0, 0, 240, 60))["ingredient_postprocessing"]

    assert post["corrected_ingredient_lines"][0]["text"] == text
    exact = post["matched_ingredient_terms"][1]
    assert exact["term_key"] == "식용색소황색제4호"
    assert exact["raw_text"] == "식용색소황색제 4 호"
    review, = post["corrections_and_suggestions"]
    assert review["raw_text"] == "식용색소황색제 5 회"
    assert review["status"] == "needs_confirmation"
    assert review["candidates"][0]["term_key"] == "식용색소황색제5호"


def test_gap_probe_can_find_a_row_without_an_initial_box(vocabulary, monkeypatch):
    photo = b"original"
    ocr = source([("포도당", y) for y in (20, 45, 70, 120)] + [("대두 함유", 106)])
    ocr["items"][-1]["bbox"] = [150, 106, 220, 126]
    ocr["input_sha256"] = sha256(photo).hexdigest()
    region = (0, 10, 240, 145)
    protected = ((150, 106, 220, 126),)
    initial = correct_ingredient_ocr(ocr, vocabulary, region, exclude_regions=protected)
    monkeypatch.setattr(ingredient_correction, "_decode_image", lambda _: np.zeros((240, 240, 3), dtype=np.uint8))

    def fake_recognize(prepared, digest):
        assert prepared.preprocessing["window_bbox_original"] == list(region)
        assert digest == ocr["input_sha256"]
        assert prepared.image_bgr[2 * (112 - 10), 2 * 170, 0] == 255
        return {**ocr, "items": [
            {"id": "new", "text": "무즙분말, 사전미등록향", "bbox": [11, 92, 128, 112]},
            {"id": "protected", "text": "탄산칼슘", "bbox": [150, 106, 220, 126]},
        ]}

    monkeypatch.setattr(ingredient_correction, "recognize_prepared", fake_recognize)
    retry = retry_unmatched_ingredients(photo, initial, vocabulary, max_windows=1)
    assert retry["target_lines"] == []
    assert retry["missing_row_bands"][0]["between_line_ids"] == ["3", "4"]
    attempt, = retry["attempts"]
    assert attempt["newly_detected_line_ids"] == ["retry_001_new"]
    assert [c["term_key"] for c in retry["new_term_candidates"]] == ["무즙분말"]
    assert [f["text"] for f in attempt["unregistered_label_fragments"]] == ["사전미등록향"]


def test_wrap_review_keeps_a_multiword_tail_and_the_evidence_for_the_split(vocabulary):
    rows = source([("포도당, 구운 뿌리", 10), ("혼합감초추출물, 포도당", 32)])["items"]
    review, = ingredient_correction._wrapped_label_reviews(rows, (0, 0, 240, 80), vocabulary.exact)

    assert review["candidate_text"] == "구운 뿌리 혼합"
    assert review["source_fragments"] == ["구운 뿌리", "혼합감초추출물"]
    assert review["following_registered_term"] == "감초추출물"
    assert review["status"] == "needs_confirmation"
