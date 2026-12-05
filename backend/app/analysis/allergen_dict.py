"""
[팀원 2] 알레르기 사전 로드 + 텍스트 → 알레르기 매칭 (핵심 로직)

matcher.py(서버용)와 scripts/*.py(사전 점검용)가 이 파일을 같이 씁니다.
→ 점검 스크립트 결과 = 실제 서버 결과가 되도록 매칭 로직을 한 곳에만 둡니다.

FastAPI·pydantic 없이도 실행되도록 표준 라이브러리 + rapidfuzz만 사용합니다.
"""
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

try:
    from rapidfuzz import fuzz
except ImportError:  # rapidfuzz 미설치 시 표준 라이브러리로 대체 (점수 계산 방식이 거의 같음)
    from difflib import SequenceMatcher

    class fuzz:  # noqa: N801
        @staticmethod
        def ratio(a: str, b: str) -> float:
            return SequenceMatcher(None, a, b).ratio() * 100


DICT_PATH = Path(__file__).parent / "allergens_ko.json"

# OCR 오인식 보정(유사도 매칭) 기준
FUZZY_MIN_LEN = 4        # 4글자 이상 동의어만 유사도 매칭 (짧은 단어는 오검출이 많음)
FUZZY_THRESHOLD = 75.0   # 4글자 중 1글자 틀림 = 75점

# 원재료 문자열에서 지울 부분
_PERCENT = re.compile(r"\d+(\.\d+)?\s*%")
# 원산지 단어('미국산', '국산')는 괄호·콜론으로 분리돼 따로 떨어지므로 단어째 버림
# (일반 '~산' 패턴은 '아황산', '구연산'까지 지워버려서 국가명 목록으로 처리)
_ORIGIN_ONLY = re.compile(
    r"^(국|국내|외국|수입|미국|중국|호주|캐나다|베트남|태국|인도네시아|말레이시아|필리핀|인도|일본|"
    r"브라질|아르헨티나|칠레|페루|뉴질랜드|독일|프랑스|이탈리아|스페인|네덜란드|덴마크|벨기에|"
    r"러시아|우크라이나|헝가리|폴란드|튀르키예|터키|미얀마|파키스탄|스리랑카|가나|코트디부아르)산"
    r"(\d+(\.\d+)?%?)?$"
)
_SUFFIX = re.compile(r"(함유|포함|등)$")
_SPLIT = re.compile(r"[,，、·/()\[\]{}<>:：;\n\r]+")


@dataclass
class Match:
    allergen: str      # 표준 항목명 (예: 우유)
    matched_text: str  # 실제로 매칭된 원재료 단어 (예: 탈지분유)
    synonym: str       # 사전의 동의어 (예: 탈지분유)
    similarity: float  # 100 = 정확히 포함, 그 미만 = 오인식 보정


@lru_cache(maxsize=1)
def load_dictionary(path: str = str(DICT_PATH)) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def clear_cache() -> None:
    """사전 파일을 수정한 뒤 다시 읽고 싶을 때 호출"""
    load_dictionary.cache_clear()


def split_tokens(text: str) -> list[str]:
    """
    원재료 텍스트 → 단어 목록
    예) '밀가루(밀:미국산), 전지분유 12.5%' → ['밀가루', '밀', '전지분유']
    """
    tokens = []
    for part in _SPLIT.split(text):
        t = _PERCENT.sub("", part).replace(" ", "")
        t = _SUFFIX.sub("", t)
        if t and not _ORIGIN_ONLY.match(t):
            tokens.append(t)
    return tokens


def match_token(token: str, dictionary: dict | None = None) -> list[Match]:
    """단어 하나가 어떤 알레르기 항목에 해당하는지 찾습니다."""
    d = dictionary or load_dictionary()
    excludes: dict = d.get("excludes", {})
    results: list[Match] = []

    for allergen, synonyms in d["allergens"].items():
        ex_words = excludes.get(allergen, [])
        if token in ex_words:
            continue

        best: Match | None = None
        for syn in synonyms:
            # 1) 단어 전체가 동의어와 같음
            if token == syn:
                best = Match(allergen, token, syn, 100.0)
                break
            # 2) 2글자 이상 동의어가 단어 안에 들어 있음 (예: 탈지분유함유물 ⊃ 탈지분유)
            #    단, '카카오버터'처럼 제외어 안에 들어간 경우는 인정하지 않음
            if len(syn) >= 2 and syn in token:
                if not any(syn in ex and ex in token for ex in ex_words):
                    best = Match(allergen, token, syn, 100.0)
                    break
        if best is None:
            # 3) OCR 오인식 보정 (예: 탈지분우 → 탈지분유)
            #    '밀가루'↔'메밀가루'처럼 한쪽이 다른 쪽에 통째로 들어 있으면 오타가 아니라 다른 단어라서 제외
            for syn in synonyms:
                if token in syn or syn in token or token in ex_words:
                    continue
                # 앞부분이 같을 때만 보정: 4글자는 앞 3글자, 5글자 이상은 앞 2글자
                # ('탈지분우'→'탈지분유' O, '차추출물'→'게추출물' X, '혼합미분'→'혼합분유' X)
                prefix = 3 if len(syn) == 4 else 2
                if len(syn) >= FUZZY_MIN_LEN and abs(len(token) - len(syn)) <= 1 and token[:prefix] == syn[:prefix]:
                    score = fuzz.ratio(token, syn)
                    if score >= FUZZY_THRESHOLD and (best is None or score > best.similarity):
                        best = Match(allergen, token, syn, round(score, 1))
        if best:
            results.append(best)
    return results


def detect_in_text(text: str, dictionary: dict | None = None) -> list[Match]:
    """텍스트 전체에서 알레르기 항목을 찾아 항목당 1개씩 반환"""
    found: dict[str, Match] = {}
    for token in split_tokens(text):
        for m in match_token(token, dictionary):
            if m.allergen not in found or m.similarity > found[m.allergen].similarity:
                found[m.allergen] = m
    return list(found.values())


def detect_names(text: str, dictionary: dict | None = None) -> set[str]:
    """detect_in_text의 간단 버전: 알레르기 항목 이름만 반환"""
    return {m.allergen for m in detect_in_text(text, dictionary)}


def parse_official_allergens(text: str, dictionary: dict | None = None) -> tuple[set[str], set[str]]:
    """
    HACCP API의 알레르기 칸(예: '밀,새우,대두,우유 함유') → (19개 표준 항목, 그 외 표현)
    그 외 표현 예: '아몬드', '참깨' (법정 표시 대상 아님)
    """
    inside, outside = set(), set()
    for token in split_tokens(text or ""):
        if token in ("없음", "알수없음", "해당없음", "해당사항없음", "무"):
            continue
        hits = match_token(token, dictionary)
        if hits:
            inside.update(m.allergen for m in hits)
        else:
            outside.add(token)
    return inside, outside


def is_caution_line(line: str, dictionary: dict | None = None) -> bool:
    """'같은 제조시설에서 제조' 같은 혼입 가능 문구인지"""
    d = dictionary or load_dictionary()
    compact = line.replace(" ", "")
    return any(kw.replace(" ", "") in compact for kw in d.get("cautionKeywords", []))


_START = re.compile(r"원\s*재\s*료\s*명?\s*(및\s*함\s*량)?\s*[:：]?")
_STOP = re.compile(
    r"(내\s*용\s*량|소\s*비\s*기\s*한|유\s*통\s*기\s*한|보\s*관\s*방\s*법|영\s*양\s*정\s*보|"
    r"제\s*조\s*원|판\s*매\s*원|품\s*목\s*보\s*고|반\s*품|교\s*환)"
)


def extract_ingredient_section(text_or_lines: str | list[str], dictionary: dict | None = None) -> str:
    """
    OCR 결과에서 '원재료명' 뒤 부분만 잘라냅니다.
    - '○○ 함유' 줄, '같은 제조시설' 줄, '내용량/소비기한' 등이 나오면 거기서 멈춤
    - 줄바꿈은 단어가 중간에 끊긴 경우가 많아서 공백 없이 이어 붙임 ('탈지분' + '유' → '탈지분유')
    못 찾으면 빈 문자열을 반환합니다 (→ UNCERTAIN 판정에 사용).
    """
    lines = text_or_lines.split("\n") if isinstance(text_or_lines, str) else list(text_or_lines)
    parts: list[str] = []
    started = False
    for line in lines:
        if not started:
            m = _START.search(line)
            if not m:
                continue
            started = True
            line = line[m.end():]
        elif is_caution_line(line, dictionary) or re.search(r"함\s*유", line):
            break
        stop = _STOP.search(line)
        if stop:
            parts.append(line[: stop.start()])
            break
        parts.append(line.strip())
    return "".join(parts)
