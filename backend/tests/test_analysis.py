"""[팀원 2] 알레르기 매칭·판정·HACCP 조회 테스트 (네트워크 없이 실행)"""
import asyncio

import pytest

pytest.importorskip("pydantic_settings")

import app.db.database as database
from app.analysis import external_api as ext
from app.analysis.allergen_dict import detect_names, split_tokens
from app.analysis.matcher import analyze_allergens
from app.schemas import CrossCheckInfo, OCRBlock, OCRResult


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.init_db()


def _ocr(lines, conf=0.9):
    blocks = [OCRBlock(text=t, bbox=[0, i * 10, 100, i * 10 + 9], confidence=conf) for i, t in enumerate(lines)]
    return OCRResult(fullText="\n".join(lines), avgConfidence=conf, imageWidth=100, imageHeight=100, blocks=blocks)


# ── 매칭 ──────────────────────────────────────
@pytest.mark.parametrize(
    "text, expected",
    [
        ("메밀가루", {"메밀"}),           # '밀'로 잡으면 안 됨
        ("카카오버터", set()),            # '우유'로 잡으면 안 됨
        ("강낭콩", set()),                # '대두'로 잡으면 안 됨
        ("굴비", set()),                  # '조개류'로 잡으면 안 됨
        ("서늘하게보관", set()),          # '게'로 잡으면 안 됨
        ("탈지분유", {"우유"}),
        ("탈지분우", {"우유"}),           # OCR 오타 보정
        ("양조간장(대두,밀)", {"대두", "밀"}),
        ("아황산나트륨", {"아황산류"}),
        ("차추출물", set()),              # '게추출물'로 보정하면 안 됨 (실제 OCR 사례)
        ("약콩분말", {"대두"}),
        ("혼합미분", set()),              # '혼합분유'로 보정하면 안 됨 (HACCP 데이터 사례)
        ("새우육수맛시즈닝", {"새우"}),   # '우육'(쇠고기)으로 잡으면 안 됨
        ("합성착향료(버터향)", set()),
        ("한우등심", {"쇠고기"}),
        ("혼합간장", {"대두", "밀"}),
        ("밀크초콜릿", {"우유"}),
        ("렌틸콩분말", set()),
    ],
)
def test_detect_names(text, expected):
    assert detect_names(text) == expected


def test_split_tokens_removes_percent_and_origin():
    assert split_tokens("밀가루45.68%(밀, 국산), 대두(미국산)") == ["밀가루", "밀", "대두"]


# ── 4단계 판정 ────────────────────────────────
def test_danger_when_user_allergen_in_ingredients():
    r = analyze_allergens(_ocr(["원재료명: 밀가루, 설탕, 전지분유, 소금, 팜유"]), ["우유"])
    assert r.verdict == "DANGER"
    milk = next(d for d in r.detected if d.allergen == "우유")
    assert milk.userAllergic and milk.matchedText == "전지분유" and milk.bbox == [0, 0, 100, 9]


def test_caution_from_same_factory_notice():
    lines = ["원재료명: 쌀가루, 설탕, 소금", "이 제품은 메밀을 사용한 제품과 같은 제조시설에서 제조하고 있습니다."]
    r = analyze_allergens(_ocr(lines), ["메밀"])
    assert r.verdict == "CAUTION"
    assert r.cautionNotices and not any(d.allergen == "메밀" for d in r.detected)


def test_safe_and_uncertain():
    lines = ["원재료명: 쌀가루, 설탕, 소금"]
    assert analyze_allergens(_ocr(lines), ["우유"]).verdict == "SAFE"
    assert analyze_allergens(_ocr(lines, conf=0.4), ["우유"]).verdict == "UNCERTAIN"
    assert analyze_allergens(_ocr(["맛있는 과자"]), ["우유"]).verdict == "UNCERTAIN"


def test_user_allergen_alias_is_normalized():
    r = analyze_allergens(_ocr(["원재료명: 쌀가루, 전란액, 설탕"]), ["계란"])
    assert r.verdict == "DANGER"


def test_cross_check_adds_missed_allergen_and_sets_agrees():
    cc = CrossCheckInfo(used=True, provider="HACCP", agrees=True, officialAllergens=["밀", "땅콩"])
    r = analyze_allergens(_ocr(["원재료명: 밀가루, 설탕, 소금"]), ["땅콩"], cross_check_info=cc)
    assert r.verdict == "DANGER"
    assert r.crossCheck.agrees is False  # OCR은 땅콩을 못 찾음
    peanut = next(d for d in r.detected if d.allergen == "땅콩")
    assert peanut.source == "barcode_api"


# ── HACCP 데이터 ──────────────────────────────
HACCP_ITEM = {
    "prdlstReportNo": "19780614001",
    "prdlstNm": "새우깡",
    "barcode": "8801043014809",
    "rawmtrl": "소맥분(밀:미국산),미강유,새우,전분",
    "allergy": "밀,새우,대두,우유 함유",
    "manufacture": "농심",
}


def test_haccp_item_to_product():
    p = ext.haccp_item_to_product(HACCP_ITEM)
    assert p["provider"] == "HACCP"
    assert p["officialAllergens"] == sorted(["밀", "새우", "대두", "우유"])
    assert p["allergensTags"] == p["officialAllergens"]


def test_haccp_unknown_barcode_is_blank():
    p = ext.haccp_item_to_product({**HACCP_ITEM, "barcode": "알수없음", "allergy": "아몬드"})
    assert p["barcode"] == "" and p["officialAllergens"] == [] and p["otherAllergens"] == ["아몬드"]


def test_parse_haccp_response_shapes_and_errors():
    data = {"header": {"resultCode": "00"}, "body": {"totalCount": 1, "items": [{"item": HACCP_ITEM}]}}
    items, total = ext.parse_haccp_response(data)
    assert total == 1 and items[0]["prdlstNm"] == "새우깡"
    with pytest.raises(RuntimeError):
        ext.parse_haccp_response({"header": {"resultCode": "30", "resultMessage": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR"}})


def test_local_lookup_by_barcode_and_name(monkeypatch):
    ext.save_haccp_products([ext.haccp_item_to_product(HACCP_ITEM)])

    async def no_off(barcode):
        raise AssertionError("로컬에 있으면 Open Food Facts를 부르면 안 됨")

    monkeypatch.setattr(ext, "fetch_openfoodfacts", no_off)
    p = asyncio.run(ext.fetch_product_by_barcode("880-1043-014809"))
    assert p["productName"] == "새우깡"
    assert asyncio.run(ext.fetch_product_by_barcode("8801043014809"))["provider"] == "HACCP"  # 캐시

    assert ext.find_local_by_name("새우 깡")["productName"] == "새우깡"
    assert ext.find_local_by_name("감자칩") is None


def test_barcode_falls_back_to_openfoodfacts(monkeypatch):
    async def fake_off(barcode):
        return {"provider": "OpenFoodFacts", "barcode": barcode, "productName": "Imported", "officialAllergens": ["우유"]}

    monkeypatch.setattr(ext, "fetch_openfoodfacts", fake_off)
    p = asyncio.run(ext.fetch_product_by_barcode("0000000000001"))
    assert p["provider"] == "OpenFoodFacts"


# ── OCR 연결 (ocr_bridge) ─────────────────────
from app.analysis.ocr_bridge import complete_analysis_response, ocr_json_to_result, to_standard_name


def _ocr_response(**overrides):
    """팀원 1의 build_analysis_response() 결과 모양 (verdict는 기본 UNCERTAIN)"""
    base = {
        "requestId": "abc",
        "ocrText": "원재료명: 밀가루, 전란액, 설탕\n\n계란, 우유 함유\n\n이 제품은 땅콩을 사용한 제품과 같은 제조시설에서 제조하고 있습니다.",
        "ingredients": ["밀가루", "전란액", "설탕"],
        "detected": [
            {"allergen": "계란", "matchedText": "계란, 우유 함유", "source": "label_notice", "userAllergic": False},
            {"allergen": "우유", "matchedText": "계란, 우유 함유", "source": "label_notice", "userAllergic": False},
        ],
        "verdict": "UNCERTAIN",
        "crossCheck": {"used": False, "provider": None, "agrees": None},
        "confidence": 0.93,
    }
    return {**base, **overrides}


def test_to_standard_name():
    assert to_standard_name("계란") == "알류(가금류)"
    assert to_standard_name("난류") == "알류(가금류)"
    assert to_standard_name("조개류") == "조개류"
    assert to_standard_name("아몬드") is None


def test_bridge_fills_detected_without_duplicates():
    r = complete_analysis_response(_ocr_response(), ["달걀"])
    names = [d["allergen"] for d in r["detected"]]
    assert sorted(names) == sorted(["밀", "알류(가금류)", "우유"])  # '계란'과 '알류(가금류)'가 하나로
    egg = next(d for d in r["detected"] if d["allergen"] == "알류(가금류)")
    assert egg["source"] == "ocr" and egg["userAllergic"] is True
    assert r["verdict"] == "DANGER"


def test_bridge_caution_safe_uncertain():
    assert complete_analysis_response(_ocr_response(), ["땅콩"])["verdict"] == "CAUTION"
    assert complete_analysis_response(_ocr_response(), ["새우"])["verdict"] == "SAFE"
    assert complete_analysis_response(_ocr_response(confidence=0.4), ["새우"])["verdict"] == "UNCERTAIN"
    assert complete_analysis_response(_ocr_response(ingredients=[], detected=[]), ["새우"])["verdict"] == "UNCERTAIN"


def test_bridge_cross_check_with_haccp_product():
    product = {"provider": "HACCP", "officialAllergens": ["밀", "우유", "대두"]}
    r = complete_analysis_response(_ocr_response(), ["대두"], official_product=product)
    assert r["crossCheck"] == {"used": True, "provider": "HACCP", "agrees": False}
    soy = next(d for d in r["detected"] if d["allergen"] == "대두")
    assert soy["source"] == "barcode_api" and r["verdict"] == "DANGER"


def test_ocr_cli_json_to_matcher():
    raw = {
        "text": "원재료명: 쌀가루, 탈지분유, 설탕",
        "items": [{"text": "원재료명: 쌀가루, 탈지분유, 설탕", "bbox": [1, 2, 300, 20],
                   "polygon": [[1, 2], [300, 2], [300, 20], [1, 20]], "confidence": 0.95}],
        "image_width": 800, "image_height": 600,
    }
    result = analyze_allergens(ocr_json_to_result(raw), ["우유"])
    assert result.verdict == "DANGER" and result.imageWidth == 800
