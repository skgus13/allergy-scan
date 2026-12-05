"""
[팀원 2] OCR 결과 → 알레르기 판정 연결

1) ① 기본 방식: OCR 원본 JSON(app.ocr.cli 출력) → OCRResult → matcher.analyze_allergens
2) ② 정밀 방식: 팀원 1의 build_analysis_response() 결과에서 비어 있는
   detected · verdict · crossCheck 를 채웁니다.

②번 사용 예 (팀원 1 코드와 함께):
    from app.ocr.analysis_output import build_analysis_response
    from app.analysis.ocr_bridge import complete_analysis_response

    response = build_analysis_response(evidence, vocabulary)          # verdict = UNCERTAIN
    response = complete_analysis_response(response, ["우유", "계란"])  # 판정 완료

이 파일은 OCR 모듈(PaddleOCR)을 import 하지 않아서, OCR 설치 없이도 실행·테스트할 수 있습니다.
"""
from __future__ import annotations

from typing import Iterable, Mapping, Optional

from app.analysis.allergen_dict import (
    detect_in_text,
    is_caution_line,
    load_dictionary,
    match_token,
    split_tokens,
)

DEFAULT_CONFIDENCE_THRESHOLD = 0.65


# ─────────────────────────────────────────────
# 공통: 알레르기 이름을 19개 표준 이름으로
# ─────────────────────────────────────────────
def to_standard_name(name: str, dictionary: dict | None = None) -> Optional[str]:
    """'계란', '난류', '달걀', '알류' → '알류(가금류)' / 19개 대상이 아니면 None"""
    d = dictionary or load_dictionary()
    name = (name or "").strip()
    if name in d["allergens"]:
        return name
    for token in split_tokens(name) or [name]:
        hits = match_token(token, d)
        if hits:
            return hits[0].allergen
    return None


def standardize_user_allergens(user_allergens: Iterable[str] | None, dictionary: dict | None = None) -> set[str]:
    d = dictionary or load_dictionary()
    result = set()
    for name in user_allergens or ():
        result.add(to_standard_name(name, d) or name.strip())
    return result


# ─────────────────────────────────────────────
# ① OCR 원본 JSON → OCRResult
# ─────────────────────────────────────────────
def ocr_json_to_result(raw: Mapping):
    """app.ocr.cli 가 저장한 JSON(text, items, image_width…) → OCRResult (engine.py와 같은 변환)"""
    from statistics import fmean

    from app.schemas import OCRBlock, OCRResult

    blocks = [
        OCRBlock(
            text=item["text"],
            bbox=[int(v) for v in item["bbox"]],
            polygon=item.get("polygon"),
            confidence=float(item["confidence"]),
        )
        for item in raw.get("items", [])
    ]
    average = fmean(b.confidence for b in blocks) if blocks else 0.0
    return OCRResult(
        fullText=raw.get("text") or "\n".join(b.text for b in blocks),
        avgConfidence=round(average, 4),
        imageWidth=int(raw.get("image_width", 0) or 0),
        imageHeight=int(raw.get("image_height", 0) or 0),
        blocks=blocks,
    )


# ─────────────────────────────────────────────
# ② build_analysis_response 결과 채우기
# ─────────────────────────────────────────────
def _caution_paragraphs(ocr_text: str, dictionary: dict) -> list[str]:
    """ocrText 안의 '같은 제조시설 / 혼입 가능' 문단 (팀원 1은 섹션을 빈 줄로 구분해 줌)"""
    paragraphs = [p.strip() for p in (ocr_text or "").split("\n\n") if p.strip()]
    if len(paragraphs) <= 1:
        paragraphs = [line.strip() for line in (ocr_text or "").splitlines() if line.strip()]
    return [p for p in paragraphs if is_caution_line(p, dictionary)]


def complete_analysis_response(
    response: Mapping,
    user_allergens: Iterable[str] | None,
    *,
    official_product: Optional[Mapping] = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> dict:
    """
    팀원 1의 build_analysis_response() 결과(dict)를 받아 판정을 채운 새 dict를 반환합니다.

    - detected: 원재료 목록 + '○○ 함유' 표시 + (있으면) HACCP 공식 정보, 19개 표준 이름으로 통일·중복 제거
    - verdict: DANGER / CAUTION / SAFE / UNCERTAIN
    - crossCheck: official_product(external_api.fetch_product_by_barcode 결과)가 있으면 일치 여부 계산
    - cautionNotices, cautionAllergens: 혼입 가능 문구와 그 안의 알레르기 (추가 필드)
    """
    d = load_dictionary()
    user_set = standardize_user_allergens(user_allergens, d)
    detected: dict[str, dict] = {}

    def add(allergen: str, matched: str, source: str) -> None:
        if allergen in detected:
            # 같은 알레르기는 한 번만. 출처 우선순위: 원재료(ocr) > 함유 표시 > 공식 데이터
            return
        detected[allergen] = {
            "allergen": allergen,
            "matchedText": matched,
            "source": source,
            "userAllergic": allergen in user_set,
        }

    # 1. 원재료 목록 (팀원 1이 사전으로 검증한 이름)
    for name in response.get("ingredients", []) or []:
        for m in detect_in_text(name, d):
            add(m.allergen, name, "ocr")

    # 2. 팀원 1이 넣은 '○○ 함유' 표시 → 표준 이름으로 바꾸고 중복 제거 ('계란' + '알류(가금류)' → 하나)
    for entry in response.get("detected", []) or []:
        standard = to_standard_name(entry.get("allergen", ""), d)
        if standard:
            add(standard, entry.get("matchedText") or entry.get("allergen", ""), entry.get("source") or "label_notice")

    # 3. 혼입 가능 문구 (직접 함유가 아니므로 detected에는 넣지 않음)
    caution_notices = _caution_paragraphs(response.get("ocrText", ""), d)
    caution_allergens = sorted({m.allergen for p in caution_notices for m in detect_in_text(p, d)})

    # 4. HACCP 등 공식 정보와 교차검증
    cross_check = {"used": False, "provider": None, "agrees": None}
    if official_product:
        official = {n for n in official_product.get("officialAllergens", []) if n in d["allergens"]}
        found_by_ocr = set(detected)
        cross_check = {
            "used": True,
            "provider": official_product.get("provider") or "HACCP",
            "agrees": official <= found_by_ocr,
        }
        for name in sorted(official - found_by_ocr):
            add(name, name, "barcode_api")
        for name in official_product.get("tracesAllergens", []) or []:
            if name in d["allergens"] and name not in caution_allergens:
                caution_allergens.append(name)

    # 5. 4단계 판정
    ingredients = response.get("ingredients") or []
    confidence = float(response.get("confidence") or 0.0)
    if any(x["userAllergic"] for x in detected.values()):
        verdict = "DANGER"
    elif set(caution_allergens) & user_set:
        verdict = "CAUTION"
    elif not ingredients or confidence < confidence_threshold:
        verdict = "UNCERTAIN"
    else:
        verdict = "SAFE"

    return {
        **response,
        "detected": list(detected.values()),
        "verdict": verdict,
        "crossCheck": cross_check,
        "cautionNotices": caution_notices,
        "cautionAllergens": sorted(caution_allergens),
    }


def text_not_found_response(error_body: Mapping | None = None) -> dict:
    """팀원 1 코드가 TEXT_NOT_FOUND(원재료를 못 찾음)를 냈을 때 화면용 응답"""
    return {
        "verdict": "UNCERTAIN",
        "detected": [],
        "ingredients": [],
        "crossCheck": {"used": False, "provider": None, "agrees": None},
        "message": (error_body or {}).get("message", "원재료 부분을 읽지 못했어요. 성분표가 잘 보이게 다시 찍어주세요."),
    }
