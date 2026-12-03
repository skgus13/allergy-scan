"""
[팀원 2] 내 사전 결과 vs HACCP 공식 알레르기 정보 비교 → 사전 정확도 측정

사용법 (backend 폴더에서):
    py scripts/compare_answer.py

입력: scripts/data/haccp_products.json (fetch_haccp.py로 받은 파일)
결과: 화면 요약 + scripts/data/compare_result.txt (상세)
"""
import json
import sys
from collections import Counter

from _common import DATA_DIR
from app.analysis.allergen_dict import detect_names, parse_official_allergens


def main():
    src = DATA_DIR / "haccp_products.json"
    if not src.exists():
        sys.exit("[오류] 데이터가 없어요. 먼저 py scripts/fetch_haccp.py --pages 3 을 실행하세요.")
    products = json.loads(src.read_text(encoding="utf-8"))

    compared = exact = no_answer = 0
    missed_count, extra_count, outside_count = Counter(), Counter(), Counter()
    missed_lines, extra_lines = [], []

    for p in products:
        raw, answer = p.get("원재료", ""), p.get("알레르기", "")
        if not raw:
            continue
        if not answer:
            no_answer += 1
            continue

        mine = detect_names(raw)
        truth, outside = parse_official_allergens(answer)
        outside_count.update(outside)
        compared += 1

        missed = truth - mine   # 정답엔 있는데 못 찾음 → 동의어 추가 필요
        extra = mine - truth    # 찾았는데 정답엔 없음 → 오검출 또는 HACCP 누락
        if not missed and not extra:
            exact += 1
        for m in sorted(missed):
            missed_count[m] += 1
            missed_lines.append(f"[놓침:{m}] {p['제품명']}\n   정답: {answer}\n   원재료: {raw}\n")
        for e in sorted(extra):
            extra_count[e] += 1
            extra_lines.append(f"[추가검출:{e}] {p['제품명']}\n   정답: {answer}\n   원재료: {raw}\n")

    pct = f"{exact / compared * 100:.1f}%" if compared else "-"
    summary = [
        "===== 비교 요약 =====",
        f"비교한 제품: {compared}개 (알레르기 정보가 비어 있어 제외: {no_answer}개)",
        f"완전 일치: {exact}개 ({pct})",
        "",
        "■ 놓친 항목 (정답에 있는데 못 찾음) → 동의어 추가 필요",
        *[f"   {k}: {v}건" for k, v in missed_count.most_common()],
        "",
        "■ 추가 검출 (찾았는데 정답에 없음) → 오검출인지, HACCP 누락인지 원재료 확인",
        *[f"   {k}: {v}건" for k, v in extra_count.most_common()],
        "",
        "■ 정답에 있지만 법정 19개 대상이 아닌 표현 (참고용)",
        *[f"   {k}: {v}건" for k, v in outside_count.most_common(15)],
    ]
    print("\n".join(summary))

    out = DATA_DIR / "compare_result.txt"
    out.write_text(
        "\n".join(summary)
        + "\n\n===== 놓친 제품 상세 =====\n\n" + "\n".join(missed_lines)
        + "\n\n===== 추가 검출 제품 상세 =====\n\n" + "\n".join(extra_lines),
        encoding="utf-8",
    )
    print(f"\n상세 내용: {out}")


if __name__ == "__main__":
    main()
