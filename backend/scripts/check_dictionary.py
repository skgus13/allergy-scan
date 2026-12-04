"""
[팀원 2] 알레르기 사전 점검: 원재료 텍스트에서 무엇을 찾았고, 사전이 모르는 단어는 무엇인지

사용법 (backend 폴더에서):
    py scripts/check_dictionary.py                  # scripts/data/sample.txt 사용
    py scripts/check_dictionary.py 다른파일.txt

서버(matcher.py)와 같은 매칭 로직(app/analysis/allergen_dict.py)을 씁니다.
"""
import sys
from collections import Counter
from pathlib import Path

from _common import DATA_DIR
from app.analysis.allergen_dict import detect_names, match_token, split_tokens


def main(path: Path):
    if not path.exists():
        sys.exit(f"[오류] {path} 파일이 없어요. 먼저 py scripts/fetch_haccp.py --pages 3 을 실행하세요.")
    unknown = Counter()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        print(f"[{line_no}] 검출: {', '.join(sorted(detect_names(line))) or '없음'}")
        for word in split_tokens(line):
            if not match_token(word):
                unknown[word] += 1

    print("\n=== 사전에 없는 원재료 (많이 나온 순) — 알레르기 관련이면 allergens_ko.json에 추가 ===")
    for word, count in unknown.most_common(50):
        print(f"{count:4d}  {word}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else DATA_DIR / "sample.txt")
