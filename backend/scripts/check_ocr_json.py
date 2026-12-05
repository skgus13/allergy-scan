"""
[팀원 2] 팀원 1이 준 OCR 결과 JSON으로 내 알레르기 판정을 한 번에 확인

사용법 (backend 폴더에서):
    py scripts/check_ocr_json.py 폴더이름 --user 우유 계란
    py scripts/check_ocr_json.py ocr_output/raw.json --user 밀

- ① OCR 원본 JSON (python -m app.ocr.cli 출력, "items"가 있음)  → matcher.analyze_allergens
- ② 분석 JSON (python -m app.ocr.auto_ingredients 출력, "ingredients"가 있음) → complete_analysis_response
두 종류가 섞여 있어도 알아서 구분합니다. 결과는 화면 + scripts/data/ocr_check_result.txt
"""
import argparse
import json
from pathlib import Path

from _common import DATA_DIR
from app.analysis.ocr_bridge import (
    complete_analysis_response,
    ocr_json_to_result,
    standardize_user_allergens,
    text_not_found_response,
)


def run_one(path: Path, user: list[str]) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    if "items" in data:
        from app.analysis.matcher import analyze_allergens

        result = analyze_allergens(ocr_json_to_result(data), user)
        kind = "① 원본"
        verdict = result.verdict
        detected = [(d.allergen, d.matchedText, d.source) for d in result.detected]
        cautions = result.cautionNotices
        ingredients = result.ingredients
    elif "ingredients" in data:
        result = complete_analysis_response(data, user)
        kind = "② 분석"
        verdict = result["verdict"]
        detected = [(d["allergen"], d["matchedText"], d["source"]) for d in result["detected"]]
        cautions = result["cautionNotices"]
        ingredients = result["ingredients"]
    elif data.get("code") == "TEXT_NOT_FOUND":
        r = text_not_found_response(data)
        return f"[{path.name}] ② 분석 → {r['verdict']} ({r['message']})"
    else:
        return f"[{path.name}] 알 수 없는 형식이라 건너뜀"

    lines = [f"[{path.name}] {kind} → {verdict}"]
    for allergen, matched, source in detected:
        mark = "★" if allergen in standardize_user_allergens(user) else " "
        lines.append(f"   {mark} {allergen:<10} ← '{matched}' ({source})")
    if cautions:
        lines.append(f"   ⚠ 혼입 문구: {' '.join(cautions[0].split())[:70]}")
    lines.append(f"   원재료 {len(ingredients)}개: {', '.join(ingredients[:12])}{' …' if len(ingredients) > 12 else ''}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=Path, help="JSON 파일 또는 JSON이 들어 있는 폴더")
    parser.add_argument("--user", nargs="*", default=[], help="사용자 알레르기 (예: 우유 계란)")
    args = parser.parse_args()

    files = sorted(args.target.glob("*.json")) if args.target.is_dir() else [args.target]
    if not files:
        raise SystemExit(f"[오류] {args.target} 에 JSON 파일이 없어요.")
    report = [f"사용자 알레르기: {', '.join(args.user) or '(없음)'}", ""]
    for f in files:
        try:
            report.append(run_one(f, args.user))
        except Exception as e:  # 한 파일이 이상해도 나머지는 계속
            report.append(f"[{f.name}] 오류: {e}")
        report.append("")
    text = "\n".join(report)
    print(text)
    out = DATA_DIR / "ocr_check_result.txt"
    out.write_text(text, encoding="utf-8")
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
