# 한국어 성분표 OCR

`backend/app/ocr/`에서 JPEG·PNG·WebP를 읽습니다. 한국어 PP-OCRv5는 CPU에서 실행되며, 첫 실행에 모델을 내려받습니다. 모든 좌표는 EXIF 방향을 반영한 원본 사진의 픽셀 기준입니다.

## 로컬 실행

Python 3.12와 Windows CPU에서 검증했습니다. 가상 환경을 활성화한 뒤 아래 명령을 저장소 루트에서 실행합니다.

```shell
cd backend
python -m pip install -r requirements.txt
python -m app.ocr.cli "photo.jpg" --retry-unread --output "ocr_output/raw.json"
```

`--retry-unread`는 신뢰도가 낮은 긴 줄과 누락 가능성이 있는 행을 잘라 읽고, 최대 2·3·4배 시도의 좌표와 신뢰도를 `label_retry`에 저장합니다. API 서버의 첫 단계만 시험하려면 `python -m uvicorn app.ocr.http_api:app --port 8001`을 실행하고 파일을 `POST /api/ocr`의 `file` 필드에 넣습니다.

## C002 사전과 분석용 JSON

식품안전나라에서 **식품(첨가물)품목제조보고(원재료)** CSV 아카이브를 받습니다. 빌더는 `PRDLST_REPORT_NO`와 `RAWMTRL_NM` 열이 있는 `C002.csv.gz`를 읽습니다. [식품안전나라 C002 안내](https://www.foodsafetykorea.go.kr/api/openApiInfo.do?svc_no=C002)

`backend/`에서 새 사전 디렉터리를 만든 뒤 사진을 분석합니다.

```shell
python -m scripts.build_ingredient_vocabulary "/path/to/C002.csv.gz" "data/c002"
python -m app.ocr.auto_ingredients "photo.jpg" --vocabulary "data/c002/ingredients.sqlite3" --output "ocr_output/analysis.json" --evidence-output "ocr_output/evidence.json"
```

재판독기는 원재료 영역을 찾고, 누락 가능성이 있는 행과 사전에서 확인이 어려운 단어 위치를 다시 읽습니다. `ingredients`에는 사전 항목과 위치별 판독 근거로 확인된 이름을 담습니다. `detected`에는 사진의 직접 함유 표시에서 읽힌 알레르기 항목이 들어갑니다. `evidence.json`에서 원본 좌표, 재판독 후보, 채택 여부를 확인할 수 있습니다. 사전 일치 원재료를 확인할 수 없는 사진의 출력은 `TEXT_NOT_FOUND`입니다. 재실행할 때는 새 JSON 경로를 지정합니다.

## 팀 API 연동

`app.ocr.engine.extract_ocr_data(image_bytes)`는 기존 `OCRResult`로 텍스트, 신뢰도, 원본 좌표를 반환합니다. `/api/v1/analyze`는 이 함수를 호출하고 기존 분석 모듈에서 사용자별 판정과 교차 조회를 처리합니다. 위 `auto_ingredients` 명령은 OCR·사전 정제 결과를 만들며 `verdict` 기본값은 `UNCERTAIN`입니다.

사전 정제 결과를 통합할 때는 아래 두 함수를 사용합니다.

```python
from app.ocr.analysis_output import build_analysis_response
from app.ocr.auto_ingredients import run_auto_ingredient_ocr
from app.ocr.ingredient_correction import IngredientVocabulary

with IngredientVocabulary(vocabulary_path) as vocabulary:
    evidence = run_auto_ingredient_ocr(image_bytes, vocabulary)
    response = build_analysis_response(evidence, vocabulary)
```

## 테스트

```shell
python -m pip install pytest
python -m pytest -q tests
```
