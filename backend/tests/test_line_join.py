"""Check split-name evidence while preserving unrelated columns and boundaries."""

from app.ocr.line_join import find_term_evidence, suggest_line_joins


def line(identifier: int, text: str, box: list[int]) -> dict:
    return {"id": f"line_{identifier:04d}", "text": text, "bbox": box, "confidence": 0.95}


def test_split_name_skips_interleaved_other_column() -> None:
    items = [
        line(19, "...비타", [24, 195, 340, 217]),
        line(20, "보관 주의사항", [355, 204, 580, 225]),
        line(21, "민C,a-아밀라아제)", [24, 217, 334, 237]),
    ]
    evidence = find_term_evidence(items, "비타민C", (0, 185, 350, 250))

    assert evidence is not None
    assert evidence["evidence_type"] == "line_join_candidate"
    assert evidence["source_line_ids"] == ["line_0019", "line_0021"]
    assert evidence["source_bboxes"] == [[24, 195, 340, 217], [24, 217, 334, 237]]


def test_delimiter_prevents_false_join_and_raw_lines_stay_unchanged() -> None:
    items = [line(1, "우유,", [10, 10, 100, 30]), line(2, "대두", [10, 33, 100, 53])]
    original = [dict(item) for item in items]

    assert suggest_line_joins(items, (0, 0, 120, 60)) == []
    assert find_term_evidence(items, "우유대두", (0, 0, 120, 60)) is None
    assert items == original


def test_join_is_only_candidate_even_when_text_looks_plausible() -> None:
    items = [
        line(19, "...폴리글리세린지방산에", [15, 579, 821, 632]),
        line(20, "스테르,프로필렌글리콜", [14, 630, 818, 686]),
    ]
    suggestions = suggest_line_joins(items, (0, 560, 840, 700))

    assert len(suggestions) == 1
    assert suggestions[0]["candidate_text"] == "폴리글리세린지방산에스테르"
    assert suggestions[0]["status"] == "needs_confirmation"


def test_official_term_can_be_seen_in_single_line() -> None:
    items = [line(1, "전란액/국산, 설탕, 밀가루[밀/미국산]", [20, 10, 400, 40])]
    evidence = find_term_evidence(items, "밀가루", (0, 0, 500, 60))

    assert evidence is not None
    assert evidence["evidence_type"] == "single_line"
    assert evidence["source_line_ids"] == ["line_0001"]


def test_short_names_do_not_match_inside_another_name_or_a_contains_statement() -> None:
    items = [
        line(1, "원재료명 및 함량: 메밀, 새우 육, 땅콩 사탕, 식물성 경화 유지 4.5％", [10, 10, 430, 40]),
        line(2, "대두(레몬에이드향) 함유", [10, 41, 430, 60]),
    ]
    region = (0, 0, 450, 70)
    for term in ("밀", "우육", "사탕", "경화유지", "대두"):
        assert find_term_evidence(items, term, region) is None
    assert find_term_evidence(items, "식물성경화유지", region)["evidence_type"] == "single_line"


def test_hyphenated_ingredient_name_across_lines() -> None:
    items = [
        line(25, "추출물, 다시마농축액),정제소금,전분, 쌀가루, L-", [796, 1163, 1456, 1203]),
        line(26, "글루탐산나트륨(향미증진제),젤라틴", [796, 1203, 1447, 1247]),
    ]
    evidence = find_term_evidence(items, "L-글루탐산나트륨", (790, 1150, 1480, 1260))

    assert evidence is not None
    assert evidence["evidence_type"] == "line_join_candidate"
    assert evidence["candidate_text"] == "L-글루탐산나트륨"
