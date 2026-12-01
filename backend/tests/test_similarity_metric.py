from scripts.evaluate_ocr_similarity import aggregate_segment_scores, edit_distance, items_in_target_box, items_outside_boxes, normalize_for_similarity, put_ingredient_heading_first, score


def test_normalization_keeps_content_but_removes_whitespace() -> None:
    assert normalize_for_similarity("원재료 Ⅳ\nL-글루탐산") == "원재료IVL-글루탐산"


def test_edit_distance_counts_insert_delete_and_substitute() -> None:
    assert edit_distance("우유,밀", "우유,밀") == 0
    assert edit_distance("우유,밀", "우유밀") == 1
    assert edit_distance("우유,밀", "우유,대두") == 2


def test_score_uses_reference_length() -> None:
    result = score("원재료명 우유", "원재료명 우유!")
    assert result["reference_characters"] == 6
    assert result["edit_distance"] == 1
    assert result["similarity"] == round(5 / 6, 6)


def test_multi_segment_score_is_weighted_by_reference_characters() -> None:
    parts = [score("우유,밀", "우유밀"), score("알레르기유발물질", "알레르기유발물질")]
    total = aggregate_segment_scores(parts)
    assert total["edit_distance"] == 1
    assert total["reference_characters"] == 12
    assert total["similarity"] == round(11 / 12, 6)


def test_standalone_ingredient_heading_is_first_without_editing_line_text() -> None:
    assert put_ingredient_heading_first("우유\n원재료명\n밀") == "원재료명\n우유\n밀"


def test_padded_crop_can_exclude_neighboring_table_row() -> None:
    items = [
        {"id": "line_0001", "text": "품목보고번호", "bbox": [0, 0, 100, 15]},
        {"id": "line_0002", "text": "우유, 밀 함유", "bbox": [0, 25, 100, 45]},
    ]
    assert [item["id"] for item in items_in_target_box(items, [0, 20, 110, 50])] == ["line_0002"]


def test_side_by_side_contains_band_is_excluded_without_losing_ingredient_end() -> None:
    items = [
        {"id": "ingredient", "text": "글리세린]", "bbox": [5, 300, 115, 335]},
        {"id": "contains", "text": "우유, 대두, 밀 함유", "bbox": [260, 300, 465, 335]},
    ]
    selected = items_outside_boxes(items, [[240, 290, 475, 345]])
    assert [item["id"] for item in selected] == ["ingredient"]
