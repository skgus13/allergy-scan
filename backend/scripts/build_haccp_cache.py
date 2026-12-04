"""
[팀원 2] HACCP 전체 제품 데이터를 로컬 DB(haccp_products)에 저장
→ 서버가 바코드·제품명으로 API를 매번 부르지 않고 바로 찾을 수 있게 합니다.

사용법 (backend 폴더에서):
    py scripts/build_haccp_cache.py              # 전체 (약 14,600개, 100개씩 약 150번 호출)
    py scripts/build_haccp_cache.py --pages 5    # 테스트용 500개만

- 인증키: backend/.env 의 HACCP_SERVICE_KEY
- 개발계정 하루 10,000회 한도 안에서 충분히 돌아갑니다 (약 150회)
- 중간에 끊기면 --start 로 이어받기: py scripts/build_haccp_cache.py --start 80
"""
import argparse
import sys
import time

from _common import get_haccp_key
from fetch_haccp import HaccpApiError, call_api_raw
from app.analysis.external_api import haccp_item_to_product, save_haccp_products
from app.db.database import init_db


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", type=int, default=0, help="받을 페이지 수 (0 = 전체)")
    parser.add_argument("--start", type=int, default=1, help="시작 페이지")
    args = parser.parse_args()

    key = get_haccp_key()
    if not key:
        sys.exit("[오류] backend/.env 에 HACCP_SERVICE_KEY=디코딩_인증키 를 적어주세요.")
    init_db()

    page, saved, total_pages = args.start, 0, None
    with_barcode = 0
    failed = []
    while True:
        try:
            items, total = call_api_raw(key, page_no=page, rows=100)
        except HaccpApiError as e:
            if total_pages is None:
                sys.exit(f"[오류] {e}\n잠시 뒤 다시 실행해 주세요.")
            print(f"  [건너뜀] {e.args[0].splitlines()[0]}", flush=True)
            failed.append(page)
            if page >= total_pages:
                break
            page += 1
            continue
        if total_pages is None:
            total_pages = (total + 99) // 100
            if args.pages:
                total_pages = min(total_pages, args.start + args.pages - 1)
            print(f"전체 {total}개 → {total_pages}페이지까지 받습니다.")
        products = [haccp_item_to_product(it) for it in items]
        saved += save_haccp_products(products)
        with_barcode += sum(1 for p in products if p["barcode"])
        print(f"  {page}/{total_pages} 페이지 저장 (누적 {saved}개)", flush=True)
        if not items or page >= total_pages:
            break
        page += 1
        time.sleep(0.2)  # 초당 호출 한도 보호

    print(f"\n완료: {saved}개 저장, 그중 바코드가 있는 제품 {with_barcode}개")
    if failed:
        print(f"\n[참고] 서버 문제로 못 받은 페이지: {failed}")
        print("나중에 이 페이지만 다시 받으려면:")
        for p in failed:
            print(f"    py scripts/build_haccp_cache.py --start {p} --pages 1")
    print("이제 서버에서 바코드/제품명 조회가 로컬 DB로 동작합니다.")


if __name__ == "__main__":
    main()
