"""
[팀원 2] HACCP 제품이미지 및 포장지표기정보 API → 원재료·알레르기 데이터 받기
(공공데이터포털 15033307 / 한국식품안전관리인증원)

사용법 (backend 폴더에서):
    py scripts/fetch_haccp.py --name 새우깡     # 제품명 검색
    py scripts/fetch_haccp.py --pages 3          # 사전 점검용 샘플 (100개 × 3페이지)

인증키: backend/.env 의 HACCP_SERVICE_KEY (일반 인증키 Decoding 값)

결과 (scripts/data/ 폴더, git에 안 올라감):
    haccp_products.json : 제품명·원재료·알레르기·바코드 등
    sample.txt          : 원재료만 한 줄에 하나씩
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from _common import DATA_DIR, get_haccp_key

# 공공데이터포털 > 마이페이지 > 활용신청 상세의 '요청주소'와 같은지 확인하세요.
BASE_URL = "https://apis.data.go.kr/B553748/CertImgListServiceV3/getCertImgListServiceV3"

FIELDS = {
    "prdlstNm": "제품명",
    "rawmtrl": "원재료",
    "allergy": "알레르기",
    "barcode": "바코드",
    "prdlstReportNo": "품목보고번호",
    "prdkind": "식품유형",
    "manufacture": "제조사",
    "seller": "판매원",
}


def call_api(service_key, page_no=1, rows=100, product_name=None):
    return call_api_raw(service_key, page_no, rows, product_name)


class HaccpApiError(Exception):
    """재시도해도 실패한 HACCP API 호출"""


# 서버가 잠깐 바쁠 때 나는 오류 → 기다렸다가 다시 시도
_TEMPORARY = ("SERVICETIMEOUT", "서비스 연결실패", "HTTP_ERROR", "DB_ERROR", "LIMITED_NUMBER")
RETRY_WAITS = (3, 8, 15, 30)  # 초


def _request_once(url):
    """1번 호출 → (텍스트, 일시적 오류 여부, 오류 설명)"""
    try:
        with urllib.request.urlopen(url, timeout=40) as resp:
            text = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:300]
        temporary = e.code >= 500 or any(k in body for k in _TEMPORARY)
        hint = "서버가 잠깐 응답하지 않음" if temporary else "인증키나 요청주소를 확인하세요"
        return None, temporary, f"HTTP {e.code} - {hint}\n{body}"
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        return None, True, f"연결 문제: {getattr(e, 'reason', e)}"
    if not text.strip().startswith("{"):
        temporary = any(k in text for k in _TEMPORARY)
        return None, temporary, "JSON이 아닌 응답:\n" + text[:500]
    return text, False, ""


def call_api_raw(service_key, page_no=1, rows=100, product_name=None):
    """HACCP API 1페이지 호출 → (원본 item 목록, 전체 건수). 일시적 오류는 자동으로 다시 시도."""
    params = {"serviceKey": service_key, "returnType": "json", "pageNo": page_no, "numOfRows": rows}
    if product_name:
        params["prdlstNm"] = product_name
    url = BASE_URL + "?" + urllib.parse.urlencode(params)

    text, error = None, ""
    for attempt, wait in enumerate((0,) + RETRY_WAITS):
        if wait:
            print(f"    서버 응답 지연 → {wait}초 뒤 다시 시도 ({attempt}/{len(RETRY_WAITS)})", flush=True)
            time.sleep(wait)
        text, temporary, error = _request_once(url)
        if text is not None or not temporary:
            break
    if text is None:
        raise HaccpApiError(f"{page_no}페이지 실패: {error}")

    data = json.loads(text)
    body = data.get("body", data.get("response", {}).get("body", {}))
    total = int(body.get("totalCount", 0) or 0)
    items = body.get("items", [])
    if isinstance(items, dict):
        items = items.get("item", [])
        if isinstance(items, dict):
            items = [items]
    return [it.get("item", it) for it in items], total


def clean(product):
    row = {}
    for api_name, our_name in FIELDS.items():
        value = product.get(api_name)
        row[our_name] = "" if value in (None, "알수없음") else str(value).strip()
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", help="검색할 제품명 (예: 새우깡)")
    parser.add_argument("--pages", type=int, default=1, help="받을 페이지 수 (1페이지 = 100개)")
    args = parser.parse_args()

    key = get_haccp_key()
    if not key:
        sys.exit("[오류] 인증키가 없어요. backend/.env 파일에 HACCP_SERVICE_KEY=디코딩_인증키 를 적어주세요.")

    results = []
    for page in range(1, args.pages + 1):
        try:
            products, total = call_api(key, page_no=page, product_name=args.name)
        except HaccpApiError as e:
            if results:
                print(f"[경고] {e}\n받은 {len(results)}개까지만 저장할게요.")
                break
            sys.exit(f"[오류] {e}\n잠시 뒤 다시 실행해 주세요.")
        print(f"{page}페이지: {len(products)}개 받음 (전체 {total}개)")
        results.extend(clean(p) for p in products)
        if not products or page * 100 >= total:
            break

    if not results:
        print("검색 결과가 없어요. 제품명을 더 짧게 해보세요.")
        return

    (DATA_DIR / "haccp_products.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    with_raw = [r for r in results if r["원재료"]]
    (DATA_DIR / "sample.txt").write_text(
        "".join(r["원재료"].replace("\n", " ") + "\n" for r in with_raw), encoding="utf-8"
    )
    print(f"\n저장 완료: scripts/data/haccp_products.json ({len(results)}개), scripts/data/sample.txt ({len(with_raw)}줄)")
    for r in results[:3]:
        print(f"- {r['제품명']}\n  알레르기: {r['알레르기'] or '(정보 없음)'}\n  원재료: {r['원재료'][:80]}...")


if __name__ == "__main__":
    main()
