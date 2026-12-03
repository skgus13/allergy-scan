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
