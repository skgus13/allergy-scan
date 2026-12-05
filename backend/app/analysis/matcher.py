"""
[팀원 2] 알레르기 분석 모듈 (서버용)
- OCR 결과(줄 단위) → 원재료 단어 분리 → 사전 매칭(정확 + RapidFuzz 오인식 보정)
- '○○ 함유' 표시란, '같은 제조시설' 혼입 문구 구분
- 4단계 판정: DANGER / CAUTION / SAFE / UNCERTAIN

실제 매칭 규칙은 allergen_dict.py 에 있습니다 (점검 스크립트와 공유).
"""
import uuid
from typing import Optional

from app.analysis.allergen_dict import (
    detect_in_text,
    extract_ingredient_section,
    is_caution_line,
    load_dictionary,
    split_tokens,
)
from app.config import settings
from app.schemas import AnalyzeResponse, CrossCheckInfo, DetectedAllergen, OCRResult

# "원재료명" 글자를 못 찾았고, 원재료 단어도 이보다 적게 추출되면 '원재료를 제대로 못 읽었다'고 보고 UNCERTAIN
MIN_INGREDIENT_COUNT = 5


def load_allergen_dictionary() -> dict:
    """GET /api/v1/allergens 응답용 (팀원 3 라우터에서 사용)"""
    return load_dictionary()


def parse_ingredients(full_text: str) -> list[str]:
    """'원재료명' 구간에서 개별 원재료 목록을 추출합니다. 구간을 못 찾으면 전체 텍스트 사용."""
    section = extract_ingredient_section(full_text) or full_text
    return [t for t in split_tokens(section) if len(t) >= 1]


def _normalize_user_allergens(user_allergens: list[str], dictionary: dict) -> set[str]:
    """사용자가 '계란', '조개' 처럼 입력해도 표준 항목명(알류(가금류), 조개류)으로 맞춰줍니다."""
    standard = set(dictionary["allergens"].keys())
    result = set()
    for name in user_allergens or []:
        name = name.strip()
        if name in standard:
            result.add(name)
            continue
        hits = detect_in_text(name, dictionary)
        if hits:
            result.update(m.allergen for m in hits)
        else:
            result.add(name)  # 사전에 없는 기타 알레르기는 그대로 유지
    return result


def analyze_allergens(
    ocr_result: OCRResult,
    user_allergens: list[str],
    barcode: Optional[str] = None,
    cross_check_info: Optional[CrossCheckInfo] = None,
) -> AnalyzeResponse:
    """팀원 1의 OCRResult와 사용자 알레르기 설정을 받아 최종 AnalyzeResponse를 반환합니다."""
    d = load_dictionary()
    user_set = _normalize_user_allergens(user_allergens, d)

    detected: dict[str, DetectedAllergen] = {}
    caution_notices: list[str] = []
    caution_allergens: set[str] = set()

    # 1. 줄(Block) 단위로 검사해서 좌표(bbox)와 출처를 함께 기록
    for block in ocr_result.blocks:
        line = block.text
        if is_caution_line(line, d):
            # '같은 제조시설' 문구 → 직접 함유가 아니라 혼입 가능
            caution_notices.append(line)
            caution_allergens.update(m.allergen for m in detect_in_text(line, d))
            continue

        source = "label_notice" if "함유" in line else "ocr"
        for m in detect_in_text(line, d):
            prev = detected.get(m.allergen)
            # 같은 항목이 여러 번 나오면: 정확 매칭 > 보정 매칭, 함유표시란 > 원재료
            better = prev is None or m.similarity > prev.similarity or (
                m.similarity == prev.similarity and source == "label_notice" and prev.source == "ocr"
            )
            if better:
                detected[m.allergen] = DetectedAllergen(
                    allergen=m.allergen,
                    matchedText=m.matched_text,
                    source=source,
                    userAllergic=m.allergen in user_set,
                    similarity=m.similarity,
                    bbox=block.bbox,
                )

    # 1-2. 줄바꿈으로 단어가 끊긴 경우('탈지분' / '유') 대비: 원재료 구간을 이어 붙여 한 번 더 검사
    lines = [b.text for b in ocr_result.blocks]
    section = extract_ingredient_section(lines, d)
    start_bbox = next((b.bbox for b in ocr_result.blocks if "원재료" in b.text.replace(" ", "")), None)
    for m in detect_in_text(section, d):
        if m.allergen not in detected:
            detected[m.allergen] = DetectedAllergen(
                allergen=m.allergen,
                matchedText=m.matched_text,
                source="ocr",
                userAllergic=m.allergen in user_set,
                similarity=m.similarity,
                bbox=start_bbox,
            )

    final_detected = list(detected.values())
    ingredients = parse_ingredients(ocr_result.fullText)
    found_section = bool(section)

    # 2. 공식 데이터(HACCP 등)에만 있는 알레르기도 반영 (OCR이 놓친 성분 보완)
    if cross_check_info and cross_check_info.used:
        # 공식 정보의 알레르기를 OCR이 모두 찾았으면 일치(agrees=True)
        ocr_found = set(detected.keys())
        official = {n for n in cross_check_info.officialAllergens if n in d["allergens"]}
        cross_check_info = cross_check_info.model_copy(update={"agrees": official <= ocr_found})
        for name in cross_check_info.officialAllergens:
            if name in d["allergens"] and name not in detected:
                final_detected.append(
                    DetectedAllergen(
                        allergen=name,
                        matchedText=name,
                        source="barcode_api",
                        userAllergic=name in user_set,
                        similarity=100.0,
                        bbox=None,
                    )
                )

    # 3. 4단계 판정
    has_user_danger = any(x.userAllergic for x in final_detected)
    has_user_caution = bool(caution_allergens & user_set)
    low_confidence = ocr_result.avgConfidence < settings.ocr_confidence_threshold
    too_little_text = not found_section and len(ingredients) < MIN_INGREDIENT_COUNT

    if has_user_danger:
        verdict = "DANGER"          # 섭취 주의: 사용자 알레르기 성분 직접 포함
    elif has_user_caution:
        verdict = "CAUTION"         # 혼입 가능: 같은 제조시설 문구에 사용자 알레르기 포함
    elif low_confidence or too_little_text or not ocr_result.fullText.strip():
        verdict = "UNCERTAIN"       # 확인 필요: 글자를 제대로 못 읽음 → 재촬영 안내
    else:
        verdict = "SAFE"            # 안전: 사용자 알레르기 성분 없음

    return AnalyzeResponse(
        requestId=f"req_{uuid.uuid4().hex[:8]}",
        verdict=verdict,
        confidence=ocr_result.avgConfidence,
        ocrText=ocr_result.fullText,
        imageWidth=ocr_result.imageWidth,
        imageHeight=ocr_result.imageHeight,
        ingredients=ingredients[:30],
        detected=final_detected,
        cautionNotices=caution_notices,
        crossCheck=cross_check_info or CrossCheckInfo(used=False),
    )
