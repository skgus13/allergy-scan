"""
[팀원 2] 외부 식품 데이터 연동 모듈
1) HACCP 제품이미지 및 포장지표기정보 API (주력, 공공데이터포털 15033307)
2) Open Food Facts (HACCP에 없는 바코드 보완)

조회 순서
- 바코드: 24시간 캐시(product_cache) → 로컬 HACCP 테이블 → Open Food Facts
- 제품명: 로컬 HACCP 테이블(정확 → 유사) → HACCP API 실시간 검색

HACCP API는 바코드 검색 파라미터가 없어서, 전체 데이터를 미리 받아 SQLite(haccp_products)에
저장해 두고 바코드로 찾습니다. 데이터 받기: py scripts/build_haccp_cache.py

반환 형식 (라우터에서 그대로 사용):
{
  "provider": "HACCP" | "OpenFoodFacts",
  "barcode", "reportNo", "productName", "manufacturer", "imageUrl",
  "ingredientsText": 원재료 원문,
  "officialAllergens": ["밀", "우유"]   # 19개 표준 항목명
  "allergensTags": officialAllergens와 같음 (기존 라우터 호환용)
  "tracesAllergens": ["땅콩"]          # 혼입 가능 (Open Food Facts traces)
  "otherAllergens": ["아몬드"]          # 공식 표시에 있지만 19개 대상이 아닌 것
}
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Optional

try:
    import httpx
except ImportError:  # 테스트 환경 등
    httpx = None

from app.analysis.allergen_dict import parse_official_allergens

try:
    from rapidfuzz import fuzz
except ImportError:
    from difflib import SequenceMatcher

    class fuzz:  # noqa: N801
        @staticmethod
        def ratio(a: str, b: str) -> float:
            return SequenceMatcher(None, a, b).ratio() * 100


HACCP_URL = "https://apis.data.go.kr/B553748/CertImgListServiceV3/getCertImgListServiceV3"
OFF_URL = "https://world.openfoodfacts.org/api/v2/product/{barcode}"
CACHE_HOURS = 24
NAME_MATCH_THRESHOLD = 85.0  # 제품명 유사도 기준 (OCR로 읽은 제품명은 오타가 있을 수 있음)

# Open Food Facts 알레르기 태그 → 국내 19개 표준 항목명
OFF_TAG_TO_KO = {
    "en:eggs": "알류(가금류)", "en:milk": "우유", "en:buckwheat": "메밀", "en:peanuts": "땅콩",
    "en:soybeans": "대두", "en:gluten": "밀", "en:wheat": "밀", "en:mackerel": "고등어",
    "en:crustaceans": "새우", "en:crab": "게", "en:shrimp": "새우", "en:pork": "돼지고기",
    "en:peach": "복숭아", "en:tomato": "토마토", "en:sulphur-dioxide-and-sulphites": "아황산류",
    "en:walnuts": "호두", "en:chicken": "닭고기", "en:beef": "쇠고기", "en:squid": "오징어",
    "en:molluscs": "조개류", "en:pine-nuts": "잣",
}


# ─────────────────────────────────────────────
# 공통 유틸
# ─────────────────────────────────────────────
def normalize_name(name: str) -> str:
    """제품명 비교용: 공백·괄호·특수문자 제거, 소문자"""
    return re.sub(r"[^0-9a-zA-Z가-힣]", "", name or "").lower()


def normalize_barcode(barcode: str) -> str:
    return re.sub(r"\D", "", barcode or "")


def _get_connection():
    from app.db.database import get_connection  # 순환 import 방지
    return get_connection()


def _clean(value) -> str:
    if value is None:
        return ""
    value = str(value).strip()
    return "" if value in ("알수없음", "없음", "null", "None") else value


def haccp_item_to_product(item: dict) -> dict:
    """HACCP API 응답 1건 → 공통 제품 형식"""
    allergy_text = _clean(item.get("allergy"))
    official, other = parse_official_allergens(allergy_text) if allergy_text else (set(), set())
    return {
        "provider": "HACCP",
        "barcode": normalize_barcode(_clean(item.get("barcode"))),
        "reportNo": _clean(item.get("prdlstReportNo")),
        "productName": _clean(item.get("prdlstNm")),
        "manufacturer": _clean(item.get("manufacture")),
        "imageUrl": _clean(item.get("imgurl1")),
        "ingredientsText": _clean(item.get("rawmtrl")),
        "allergyText": allergy_text,
        "officialAllergens": sorted(official),
        "allergensTags": sorted(official),
        "tracesAllergens": [],
        "otherAllergens": sorted(other),
    }


def parse_haccp_response(data: dict) -> tuple[list[dict], int]:
    """HACCP JSON 응답 → (item 목록, 전체 건수). 응답 모양이 조금씩 달라도 처리"""
    body = data.get("body") or data.get("response", {}).get("body", {}) or {}
    header = data.get("header") or data.get("response", {}).get("header", {}) or {}
    code = str(header.get("resultCode", "00"))
    if code not in ("00", "0", "INFO-000"):
        raise RuntimeError(f"HACCP API 오류 {code}: {header.get('resultMessage', '')}")
    items = body.get("items", []) or []
    if isinstance(items, dict):
        items = items.get("item", []) or []
        if isinstance(items, dict):
            items = [items]
    total = int(body.get("totalCount", 0) or 0)
    return [it.get("item", it) for it in items], total


# ─────────────────────────────────────────────
# 로컬 HACCP 테이블 (전체 데이터 저장)
# ─────────────────────────────────────────────
def init_haccp_table(conn=None) -> None:
    own = conn is None
    conn = conn or _get_connection()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS haccp_products (
            report_no TEXT PRIMARY KEY,
            barcode TEXT,
            name TEXT NOT NULL,
            name_norm TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_haccp_barcode ON haccp_products(barcode)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_haccp_name ON haccp_products(name_norm)")
    conn.commit()
    if own:
        conn.close()


def save_haccp_products(products: list[dict], conn=None) -> int:
    """공통 형식 제품 목록을 haccp_products에 저장(있으면 갱신). 저장 건수 반환"""
    own = conn is None
    conn = conn or _get_connection()
    init_haccp_table(conn)
    now = datetime.now().isoformat(timespec="seconds")
    count = 0
    for p in products:
        key = p.get("reportNo") or f"name:{normalize_name(p['productName'])}"
        if not p.get("productName"):
            continue
        conn.execute(
            "INSERT OR REPLACE INTO haccp_products VALUES (?, ?, ?, ?, ?, ?)",
            (key, p.get("barcode") or None, p["productName"], normalize_name(p["productName"]),
             json.dumps(p, ensure_ascii=False), now),
        )
        count += 1
    conn.commit()
    if own:
        conn.close()
    return count


def find_local_by_barcode(barcode: str) -> Optional[dict]:
    barcode = normalize_barcode(barcode)
    if not barcode:
        return None
    conn = _get_connection()
    try:
        init_haccp_table(conn)
        row = conn.execute(
            "SELECT payload_json FROM haccp_products WHERE barcode = ? LIMIT 1", (barcode,)
        ).fetchone()
    finally:
        conn.close()
    return json.loads(row["payload_json"]) if row else None


def find_local_by_name(name: str) -> Optional[dict]:
    """제품명 정확 일치 → 포함 관계 → 유사도 순으로 찾기"""
    target = normalize_name(name)
    if len(target) < 2:
        return None
    conn = _get_connection()
    try:
        init_haccp_table(conn)
        row = conn.execute(
            "SELECT payload_json FROM haccp_products WHERE name_norm = ? LIMIT 1", (target,)
        ).fetchone()
        if row:
            return json.loads(row["payload_json"])
        # 후보를 좁힌 뒤 유사도 비교 (앞 2글자가 같은 제품)
        rows = conn.execute(
            "SELECT name_norm, payload_json FROM haccp_products WHERE name_norm LIKE ?",
            (target[:2] + "%",),
        ).fetchall()
    finally:
        conn.close()
    return _best_by_name(target, [(r["name_norm"], r["payload_json"]) for r in rows])


def _best_by_name(target: str, candidates: list[tuple[str, str]]) -> Optional[dict]:
    best, best_score = None, 0.0
    for name_norm, payload in candidates:
        score = fuzz.ratio(target, name_norm)
        if score > best_score:
            best, best_score = payload, score
    if best is not None and best_score >= NAME_MATCH_THRESHOLD:
        product = json.loads(best) if isinstance(best, str) else best
        product["nameSimilarity"] = round(best_score, 1)
        return product
    return None


# ─────────────────────────────────────────────
# 24시간 캐시 (product_cache 테이블, 팀원 3 DB)
# ─────────────────────────────────────────────
def _cache_get(barcode: str) -> Optional[dict]:
    conn = _get_connection()
    try:
        row = conn.execute(
            "SELECT payload_json, cached_at FROM product_cache WHERE barcode = ?", (barcode,)
        ).fetchone()
    except Exception:
        return None
    finally:
        conn.close()
    if not row:
        return None
    if datetime.now() - datetime.fromisoformat(row["cached_at"]) > timedelta(hours=CACHE_HOURS):
        return None
    return json.loads(row["payload_json"])


def _cache_put(barcode: str, product: dict) -> None:
    conn = _get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO product_cache VALUES (?, ?, ?, ?)",
            (barcode, product["provider"], json.dumps(product, ensure_ascii=False),
             datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
    except Exception as e:
        print(f"[WARN] 제품 캐시 저장 실패: {e}")
    finally:
        conn.close()


# ─────────────────────────────────────────────
# 실시간 API 호출
# ─────────────────────────────────────────────
async def search_haccp_api(product_name: str, rows: int = 20) -> list[dict]:
    """HACCP API에서 제품명으로 검색 (인증키 없거나 실패하면 빈 목록)"""
    from app.config import settings

    if not settings.haccp_service_key or httpx is None:
        return []
    params = {
        "serviceKey": settings.haccp_service_key,
        "returnType": "json",
        "pageNo": 1,
        "numOfRows": rows,
        "prdlstNm": product_name,
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(HACCP_URL, params=params)
            resp.raise_for_status()
            items, _ = parse_haccp_response(resp.json())
    except Exception as e:
        print(f"[WARN] HACCP API 조회 실패 ({product_name}): {e}")
        return []
    products = [haccp_item_to_product(it) for it in items]
    if products:
        save_haccp_products(products)  # 다음 조회부터 로컬에서 바로 찾기
    return products


async def fetch_openfoodfacts(barcode: str) -> Optional[dict]:
    from app.config import settings

    if httpx is None:
        return None
    params = {"fields": "product_name,ingredients_text,allergens_tags,traces_tags,image_url"}
    headers = {"User-Agent": settings.openfoodfacts_user_agent}
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(OFF_URL.format(barcode=barcode), params=params, headers=headers)
            if resp.status_code != 200:
                return None
            data = resp.json()
    except Exception as e:
        print(f"[WARN] Open Food Facts 조회 실패 ({barcode}): {e}")
        return None
    if data.get("status") != 1:
        return None
    p = data.get("product", {})
    allergens = sorted({OFF_TAG_TO_KO[t] for t in p.get("allergens_tags", []) if t in OFF_TAG_TO_KO})
    traces = sorted({OFF_TAG_TO_KO[t] for t in p.get("traces_tags", []) if t in OFF_TAG_TO_KO})
    return {
        "provider": "OpenFoodFacts",
        "barcode": barcode,
        "reportNo": "",
        "productName": p.get("product_name", ""),
        "manufacturer": "",
        "imageUrl": p.get("image_url", ""),
        "ingredientsText": p.get("ingredients_text", ""),
        "allergyText": ", ".join(p.get("allergens_tags", [])),
        "officialAllergens": allergens,
        "allergensTags": allergens,
        "tracesAllergens": traces,
        "otherAllergens": [],
    }


# ─────────────────────────────────────────────
# 라우터에서 부르는 함수
# ─────────────────────────────────────────────
async def fetch_product_by_barcode(barcode: str) -> Optional[dict]:
    """바코드 → 캐시 → 로컬 HACCP → Open Food Facts"""
    barcode = normalize_barcode(barcode)
    if not barcode:
        return None
    cached = _cache_get(barcode)
    if cached:
        return cached
    product = find_local_by_barcode(barcode) or await fetch_openfoodfacts(barcode)
    if product:
        _cache_put(barcode, product)
    return product


async def fetch_product_by_name(product_name: str) -> Optional[dict]:
    """제품명(OCR로 읽은 이름 포함) → 로컬 HACCP → HACCP API 실시간 검색"""
    if not product_name or len(normalize_name(product_name)) < 2:
        return None
    product = find_local_by_name(product_name)
    if product:
        return product
    results = await search_haccp_api(product_name)
    target = normalize_name(product_name)
    return _best_by_name(
        target, [(normalize_name(p["productName"]), json.dumps(p, ensure_ascii=False)) for p in results]
    )
