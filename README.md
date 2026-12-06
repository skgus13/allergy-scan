# 성분표 알레르기 분석 웹 서비스 (AllergyScan)

웹사이트(Frontend + Backend) 기반으로 식품 성분표 사진 촬영, **PaddleOCR** 텍스트/좌표 추출, **RapidFuzz + 공공데이터(HACCP)** 기반 알레르기 분석 및 시각화를 수행하는 프로젝트입니다.

> **주의사항**: 본 서비스의 분석 결과는 참고용이며, 최종 판단은 반드시 제품 포장지 원문을 확인해야 합니다.

---

## 문서 바로가기
- **[한국어 OCR 실행 및 연동](./docs/OCR.md)**
- **[API 명세서 (외부 API & 자체 백엔드 API)](./docs/API_SPEC.md)**
- **[팀원 간 JSON 데이터 포맷 정의서](./docs/DATA_CONTRACTS.md)**
- **[개발·배포 트러블슈팅 기록](./docs/TROUBLESHOOTING.md)**
- **[실행 화면 (시연 스크린샷 10장)](./docs/DEMO.md)**
---

## 프로젝트 개요 및 기술 스택

| 구분 | 사용 기술 | 담당 역할 |
| :--- | :--- | :--- |
| **Frontend** | React (Vite), HTML/CSS | 사용자 웹 화면(UI/UX), 카메라 연동, Bounding Box 시각화 |
| **Backend** | Python, FastAPI | 사진 업로드, 모듈(OCR/분석) 연결 및 REST API 제공 |
| **Image & OCR** | OpenCV, PaddleOCR (PP-OCRv5) | 이미지 전처리, 한국어/영어 텍스트 및 좌표(Bounding Box) 추출 |
| **Analysis** | Python, RapidFuzz | 문자열 유사도 분석, 알레르기 동의어 매칭 |
| **Database** | SQLite (`sqlite3`) | 사용자 알레르기 설정 및 검사 기록 저장 |
| **External API** | HACCP 포장지표기정보 API, 식품안전나라 | 품목보고번호·제품명 기반 공식 원재료 및 알레르기 데이터 참고 |

---

## 폴더 구조 (Directory Structure)

```text
allergy-scan/
├── LICENSE                      # MIT 라이선스
├── docker-compose.yml           # Linux 기반 Backend + Frontend 일괄 실행
├── docs/
│   ├── OCR.md                   # 한국어 OCR 실행 및 연동 가이드
│   ├── API_SPEC.md              # 외부 API 및 자체 백엔드 API 상세 명세서
│   ├── DATA_CONTRACTS.md        # OCR ↔ 분석 ↔ 웹 JSON 데이터 포맷
│   └── TROUBLESHOOTING.md       # 개발·배포 오류 해결 과정 기록
├── sample_images/               # 테스트용 성분표 이미지 보관 폴더 (3~5장 확보용)
├── backend/                     # FastAPI 백엔드 및 OCR/분석 모듈
│   ├── .env.example             # 환경변수 템플릿 (공공데이터 API 키 등)
│   ├── requirements.txt         # Python 패키지 의존성 목록
│   └── app/
│       ├── main.py              # FastAPI 엔트리포인트
│       ├── config.py            # 환경변수 및 설정 로드
│       ├── schemas.py           # Pydantic 공통 요청/응답 모델
│       ├── api/
│       │   └── v1.py            # /api/v1/* 엔드포인트 라우터 
│       ├── db/
│       │   └── database.py      # SQLite 테이블(User, Allergy, History)
│       ├── ocr/                 # 이미지 전처리 & PaddleOCR 모듈
│       │   ├── preprocessing.py # 사진 전처리와 원본 좌표 복원
│       │   ├── engine.py        # 팀 API의 OCRResult 연동
│       │   └── auto_ingredients.py # 원재료 영역 탐색, 재판독 및 사전 검증
│       └── analysis/            # 알레르기 분석 & 외부 API 연동 모듈
│           ├── allergens_ko.json# 국내 알레르기 의무 표시 19종 및 동의어 사전
│           ├── matcher.py       # OCR 후처리, 성분 분리, RapidFuzz 유사도 매칭 및 4단계 판정
│           └── external_api.py  # HACCP 공공데이터 조회
└── frontend/                    # React (Vite) 프론트엔드
    ├── package.json
    ├── vite.config.js
    ├── index.html
    └── src/
        ├── App.jsx
        ├── api/client.js        # FastAPI 백엔드 통신 클라이언트
        ├── components/          # BoundingBoxOverlay 등 시각화 컴포넌트
        └── pages/               # Home(설정), Scan(촬영/업로드), Result(결과), History(기록)
```

## Git 브랜치 

### 브랜치 구조
- `main`: 배포 및 최종 통합 브랜치 (PR을 통해 병합)
- `ocr`: `backend/app/ocr/` 중심
- `analysis`: `backend/app/analysis/` 중심
- `frontend`: `frontend/` 및 `backend/app/api/`, `db/` 중심

### 로컬 실행 방법

#### 1) Backend (FastAPI, Python 3.12 권장)
```bash
cd backend
# Windows CPU 환경의 PaddleOCR은 Python 3.12 기준 검증
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Mac/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env

uvicorn app.main:app --reload --port 8000
```
- 서버 실행 후 Swagger UI 문서: `http://localhost:8000/docs`

#### 1-1) 알레르기 사전 점검 스크립트
`backend/.env`에 `HACCP_SERVICE_KEY`(공공데이터포털 Decoding 키)를 넣은 뒤, `backend` 폴더에서 실행합니다.
```bash
py scripts/fetch_haccp.py --pages 3    # HACCP 제품 300개 원재료·알레르기 받기 → scripts/data/
py scripts/check_dictionary.py         # 사전이 모르는 원재료 목록
py scripts/compare_answer.py           # HACCP 공식 알레르기 정보와 비교 (정확도)
```
- 매칭 규칙은 `backend/app/analysis/allergen_dict.py` 한 곳에 있고, 서버(`matcher.py`)와 스크립트가 같이 씁니다.

**HACCP 제품명 조회 준비 (서버 실행 전 1회)**
```bash
py scripts/build_haccp_cache.py        # HACCP 전체 제품(약 1.4만 개)을 로컬 DB에 저장 (약 150회 호출)
py -m pytest tests/test_analysis.py    # 분석 모듈 테스트
```
- 전체 데이터를 `allergy_scan.db`의 `haccp_products` 테이블에 저장해 두고 제품명으로 조회합니다.
- 조회 순서: 제품명 → 로컬 HACCP(유사도) → HACCP API 실시간 검색

**OCR 결과와 연결 (`app/analysis/ocr_bridge.py`)**
- ① 기본 방식(`extract_ocr_data`) 결과는 `matcher.analyze_allergens`가 그대로 판정합니다.
- ② 정밀 방식은 `build_analysis_response()` 결과를 `complete_analysis_response(response, 사용자_알레르기)`에 넣으면 `detected`·`verdict`가 채워집니다. 알레르기 이름은 19개 표준 이름으로 통일됩니다(계란·난류 → 알류(가금류)). (CLI/검증 스크립트용)
- OCR JSON 한 번에 확인: `py scripts/check_ocr_json.py ocr_output --user 우유 계란`
- 동의어 추가·제외는 `backend/app/analysis/allergens_ko.json`의 `allergens` / `excludes`를 수정합니다.

#### 2) Frontend (React + Vite)
```bash
cd frontend
npm install
npm run dev
```
- 브라우저 접속: `http://localhost:5173`

---

### Docker로 한 번에 실행하기 (Linux 환경 재현)
OS나 로컬 Python 버전(3.12)과 무관하게 **Linux 컨테이너 환경**에서 백엔드와 프론트엔드를 한 번에 재현할 수 있습니다.

```bash
docker compose up --build
```
- Frontend: `http://localhost:5173`
- Backend Swagger UI: `http://localhost:8000/docs`
- *(최초 1회 분석 시 PaddleOCR 한국어 모델이 자동 다운로드되며, `paddle_cache` 볼륨에 캐시됩니다.)*

---

## 검증 결과

| 검증 항목 | 실행 명령어 | 결과 |
| :--- | :--- | :--- |
| **백엔드 OCR·분석·API 단위 테스트** | `cd backend && pytest -q tests` | **120 passed** (2.03s) |
| **HACCP 데이터 기반 알레르기 사전 정밀도** | `cd backend && py scripts/compare_answer.py` | **정밀도 96.3%** (PR #9) |
| **프론트엔드 프로덕션 빌드** | `cd frontend && npm run build` | 정상 빌드 확인 (`dist/`) |

---

## 오픈소스 라이선스 및 출처

본 프로젝트는 [MIT License](./LICENSE)를 따릅니다. 사용된 주요 오픈소스 라이브러리 및 공공데이터 출처는 다음과 같습니다.

| 이름 | 용도 | 라이선스 | 출처 |
| :--- | :--- | :--- | :--- |
| **PaddleOCR / PaddlePaddle** | 한국어·영어 성분표 OCR | Apache-2.0 | https://github.com/PaddlePaddle/PaddleOCR |
| **OpenCV (`opencv-contrib-python`)** | 이미지 전처리 및 기하 보정 | Apache-2.0 | https://github.com/opencv/opencv |
| **RapidFuzz** | 문자열 유사도 기반 알레르기 매칭 | MIT | https://github.com/rapidfuzz/RapidFuzz |
| **FastAPI / Uvicorn** | 백엔드 REST API 서버 | MIT / BSD-3-Clause | https://github.com/fastapi/fastapi |
| **React / Vite** | 프론트엔드 웹 UI 및 빌드 | MIT | https://github.com/facebook/react |
| **HACCP 제품이미지 및 포장지표기정보** | 알레르기 사전 검증용 공공데이터 | 공공누리 | 공공데이터포털 (한국식품안전관리인증원) |
| **식품안전나라 C002 (품목제조보고)** | 원재료 어휘 사전 빌드 | 공공누리 | 식품의약품안전처 식품안전나라 |
