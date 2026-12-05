# 개발 트러블슈팅 기록 (Troubleshooting)

프로젝트 개발 및 통합 과정에서 발생한 주요 기술 문제와 원인 분석, 해결 방법을 기록합니다.

---

## 1. Python 3.13 환경에서 `paddlepaddle` 설치·실행 실패
- **오류 발생**: 로컬 개발 PC(Python 3.13)에서 `pip install -r backend/requirements.txt` 실행 시 `paddlepaddle==3.2.0` 휠이 설치되지 않거나 `No module named 'paddle'` 오류로 `/api/v1/analyze`가 `502 UPSTREAM_ERROR` 반환
- **원인 분석**: `paddlepaddle==3.2.0`은 Python 3.12 이하 환경에서 공식 휠을 제공하며, Python 3.13과 호환되지 않음
- **해결 방법**:
  1. `uv venv --python 3.12`로 Python 3.12 전용 가상환경을 분리해 `paddlepaddle==3.2.0`, `paddleocr==3.5.0` 정상 설치 및 로딩 확인
  2. 다른 팀원·평가 환경에서도 OS/Python 버전 차이 없이 동일하게 실행되도록 Linux 기반 `backend/Dockerfile` (`python:3.12-slim`) 및 `docker-compose.yml` 구성

---

## 2. 한국 식품 성분표의 작은 글씨·곡면 포장 OCR 오인식
- **오류 발생**: 기본 PaddleOCR 1회 호출만으로는 곡면 포장·빛 반사·밀집된 성분표에서 일부 원재료 글자가 누락되거나 오인식됨
- **원인 분석**: 저신뢰도 줄과 누락 행이 단일 해상도 추론에서 복구되지 않으며, EXIF 회전 정보가 반영되지 않으면 프론트엔드 Bounding Box 좌표가 어긋남
- **해결 방법**:
  1. EXIF 방향을 반영한 원본 픽셀 좌표계로 통일 (`preprocessing.py`)
  2. 신뢰도가 낮은 줄과 누락 행을 2×/3×/4× 배율로 잘라 재판독하는 파이프라인(`label_retry.py`, `progressive_retry.py`, `focused_retry.py`) 및 식품안전나라 C002 사전 기반 보정 구현
  3. 백엔드 단위 테스트 120건 작성 및 전체 통과(`120 passed`)

---

## 3. 알레르기 사전 매칭 오탐(False Positive) 개선
- **오류 발생**: 단순 문자열 포함 검사(`in`)만 사용하면 알레르기와 무관한 복합어(예: `코코아`·`대추` 등 유사 문자열이나 예외 원료)에서 오탐 발생
- **원인 분석**: 식약처 19종 알레르기 표준명과 실제 제품 포장지의 파생 원료·동의어·예외어 간의 정교한 규칙 부족
- **해결 방법**:
  1. 공공데이터포털 HACCP 제품 데이터를 수집(`scripts/fetch_haccp.py`)하고 공식 알레르기 표시와 비교 검증(`scripts/compare_answer.py`)
  2. `backend/app/analysis/allergens_ko.json`에 동의어 및 제외어(`excludes`)를 보강하고 `allergen_dict.py`로 매칭 규칙을 일원화하여 정밀도 **96.3%** 달성 (PR #9)
