from app.ocr.section_parse import direct_contains_names, extract_facility_statement, extract_may_contain_statement, reorder_split_ingredient_heading, suggest_allergen_list_separators, suggest_curly_closing_braces, truncate_at_facility_end, truncate_at_may_contain_end


def test_direct_contains_reads_explicit_top_level_names():
    assert direct_contains_names("대두(레몬에이드향) 함유") == ["대두"]
    assert direct_contains_names("알레르기 유발물질 우유, 밀, 조개류(홍합, 굴 포함) 함유.") == ["우유", "밀", "조개류"]


def test_direct_contains_requires_an_affirmative_complete_label():
    for text in ("대두 함유하지 않음", "대두, 밀 혼입 가능성 있음", "대두(레몬에이드향 함유", "대두,밀,우유 5"):
        assert direct_contains_names(text) == []


def test_finds_statement_inside_adjacent_notices_without_changing_ocr_text():
    raw = "및반품이가능합니다.이제품은\n계란우유를사용한제품과같은시설에서제조하고있습니다조리시"
    result = extract_facility_statement(raw)
    assert result is not None
    assert result["text"] == "이제품은\n계란우유를사용한제품과같은시설에서제조하고있습니다"
    assert raw[result["source_start"]:result["source_end"]] == result["text"]


def test_uses_last_bullet_before_facility_end_and_keeps_terminal_period():
    raw = "·보관안내입니다.\n·잣,땅콩을사용한제품과같은시설에서제조하고 있습니다.직사광선주의"
    result = extract_facility_statement(raw)
    assert result is not None
    assert result["text"] == "·잣,땅콩을사용한제품과같은시설에서제조하고 있습니다."


def test_does_not_invent_a_statement_from_missing_boundaries():
    assert extract_facility_statement("계란우유를사용한시설에서제조하고있습니다") is None
    assert extract_facility_statement("·계란우유를사용한시설에서") is None


def test_truncates_only_the_notice_after_a_facility_end_in_selected_region():
    raw = "!설에서 제조하고 있습니다.·본 제품은 공정거래"
    result = truncate_at_facility_end(raw)
    assert result is not None
    assert result["text"] == "!설에서 제조하고 있습니다."
    assert raw[result["source_start"]:result["source_end"]] == result["text"]
    assert truncate_at_facility_end("!설에서 제조하고") is None


def test_may_contain_boundary_spans_printed_line_wrap_without_adjacent_notices():
    raw = "·사용 및 보관시 주의사항:실온보관·알\n류,우유,메밀,잣 혼입가능\n성 있음·부정·불량식품"
    result = extract_may_contain_statement(raw)
    assert result is not None
    assert result["text"] == "·알\n류,우유,메밀,잣 혼입가능\n성 있음"
    assert raw[result["source_start"]:result["source_end"]] == result["text"]


def test_may_contain_keeps_immediately_preceding_heading_when_no_bullet():
    result = extract_may_contain_statement("주의사항 알류(달걀),메밀 혼입 가능성 있음 일부 제품")
    assert result is not None
    assert result["text"] == "주의사항 알류(달걀),메밀 혼입 가능성 있음"
    assert extract_may_contain_statement("메밀,잣 혼입 가능성 있음") is None


def test_truncates_after_may_contain_ending_without_correcting_misspelled_heading():
    raw = "추의사항 알류(달갈),메밀 혼입 가능성 있음 일부 제품의 검은 부분"
    result = truncate_at_may_contain_end(raw)
    assert result is not None
    assert result["text"] == "추의사항 알류(달갈),메밀 혼입 가능성 있음"
    assert raw[result["source_start"]:result["source_end"]] == result["text"]
    assert truncate_at_may_contain_end("추의사항 알류(달갈),메밀") is None


def test_facility_statement_retains_printed_asterisk_bullet():
    raw = "* 이 제품은 계란, 호두를 사용한 제품과 같은 제조시설에서 제조하고 있습니다. * 다른 공지"
    result = extract_facility_statement(raw)
    assert result is not None
    assert result["text"] == "* 이 제품은 계란, 호두를 사용한 제품과 같은 제조시설에서 제조하고 있습니다."


def test_facility_statement_stops_at_past_tense_production_end():
    raw = "주의사항\n이 제품은 메밀을 사용한 제품과 같은 제조시설에서 생산하였습니다.일부 제품"
    result = extract_facility_statement(raw)
    assert result is not None
    assert result["text"] == "이 제품은 메밀을 사용한 제품과 같은 제조시설에서 생산하였습니다."


def test_reorders_only_standalone_ingredient_heading_continuation():
    raw = "원재료명\n무38.92%(국산), 대파18.68%\n및함량\n(국산),한우사골농축액"
    result = reorder_split_ingredient_heading(raw)
    assert result is not None
    assert result["text"] == "원재료명\n및함량\n무38.92%(국산), 대파18.68%\n(국산),한우사골농축액"
    assert reorder_split_ingredient_heading("원재료명\n및함량\n무38.92%") is None
    assert reorder_split_ingredient_heading("원재료명 및 함량\n무38.92%") is None


def test_suggests_only_missing_commas_between_recognized_facility_allergens():
    raw = "·이제품은\n계란,우유,대두게 돼지고기,닭고기\n토마토 오징어,조개류굴,전복,홍합 포함를사용한제품과같은제조시설에서제조하고있습니다"
    result = suggest_allergen_list_separators(raw)
    assert result is not None
    assert [x["after"] for x in result["insertions"]] == ["대두", "게", "닭고기", "토마토"]
    assert "대두,게, 돼지고기,닭고기,\n토마토, 오징어" in result["text"]
    assert "조개류굴" in result["text"]
    assert raw.startswith("·이제품은")


def test_separator_suggestion_requires_explicit_facility_boundaries():
    assert suggest_allergen_list_separators("계란우유를사용한제품과같은시설에서제조하고있습니다") is None
    assert suggest_allergen_list_separators("이제품은 계란우유 함유") is None
    assert suggest_allergen_list_separators("이제품은 계란,우유를사용한제품과같은시설에서제조하고있습니다") is None


def test_suggests_missing_comma_in_bullet_started_facility_list():
    raw = "·우유,메밀,호두\n닭고기,조개류(굴,전복 포함),잣을 사용한 제품과 같은 시설에서 제조하고 있습니다."
    result = suggest_allergen_list_separators(raw)
    assert result is not None
    assert result["text"] == raw.replace("호두\n닭고기", "호두,\n닭고기")
    assert result["insertions"] == [{"after": "호두", "before": "닭고기", "source_index": raw.index("호두") + len("호두")}]
    assert suggest_allergen_list_separators(result["text"]) is None


def test_suggests_only_mismatched_curly_closing_braces():
    raw = "[한우사골추출물89%{한우사골뼈(국산),정제수)정제소금(국산)],북어{명태(러시아산))"
    result = suggest_curly_closing_braces(raw)
    assert result is not None
    assert result["text"] == "[한우사골추출물89%{한우사골뼈(국산),정제수}정제소금(국산)],북어{명태(러시아산)}"
    assert len(result["replacements"]) == 2
    assert suggest_curly_closing_braces(result["text"]) is None
    assert suggest_curly_closing_braces("정제수)원재료") is None
    assert suggest_curly_closing_braces("{정제수}") is None
