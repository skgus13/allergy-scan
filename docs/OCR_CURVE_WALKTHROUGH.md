# 몬스터 원재료 라벨을 펴고 슬라이딩 OCR한 과정

**원본 사진 → 1차 OCR로 원재료 영역 찾기 → 원통 곡면 펴기 → 왼쪽·가운데·오른쪽 창으로 자르기 → 각 창을 2배로 확대해 OCR → 원본에 좌표 복원.** 아래 이미지는 이 순서대로 배치했다. 왼쪽·가운데·오른쪽 창은 같은 모델로 다시 실행했고, 당시 저장한 판독문과 원본 좌표가 모두 일치했다.

## 1. 원본에서 원재료 영역을 자른다

![몬스터 전체 사진과 1차 OCR에서 원재료 영역을 찾은 위치](images/ocr-comparisons/monster-photo-and-crop.png)

[촬영 원본](images/ocr-curve/monster-photo.png) · [검출 위치 표시 사진](images/ocr-curve/monster-photo-with-ocr-anchors.jpg)

PaddleOCR의 원재료명 줄 `line_0006`은 `[377, 517, 730, 551]`, 품목보고번호 줄 `line_0016`은 `[384, 798, 616, 843]`에 있었다. 원재료명 줄의 좌우에 7px, 위에 4px를 더했다. 아래쪽은 품목보고번호 줄의 위에서 1/4만큼 들어간 y=809로 정했다. 빨간 영역 **`[370, 513, 737, 809]`**을 자르면 367 × 296 px가 된다.

![원본 사진에서 실제로 잘라낸 367픽셀 너비의 원재료 영역](images/ocr-cases/monster-curve-original.png)

## 2. 왼쪽과 오른쪽을 더 펴는 원통 보정

캔 단면을 원으로 근사했다. 이 사진에서 육안으로 잡은 가로 중심축은 **원본 x=548 px**, 겉보기 반경은 **214 px**다. 정면에서 찍은 원통이라고 가정하면, 사진의 가로 위치 `x`는 원통의 둘레 각도 `θ = asin((x - 중심축) / 반경)`에 대응한다. 양 끝에서 각도가 더 빨리 변하므로, 각도가 같은 간격이 되도록 픽셀을 다시 배치하면 바깥쪽이 중앙보다 더 넓어진다.

![캔 라벨의 곡면 보정 전 367 px, 중간 단계 404 px, 완료 441 px 비교](images/ocr-comparisons/cylinder-unwrapping-stages.png)

[보정 전](images/ocr-cases/monster-curve-original.png) · [중간 단계](images/ocr-curve/monster-half-unwarped.png) · [곡면 보정 완료](images/ocr-cases/monster-curve-unwarped.png)

가운데 이미지는 원래 가로 위치와 보정한 가로 위치를 50%씩 섞어 직접 만든 중간 프레임이다. 비교 실험에서 전체 영역을 OCR한 입력은 왼쪽(0%)과 오른쪽(100%)이다. 세로 좌표는 모든 단계에서 유지했다.

![보정 전, 중간, 완료 단계에서 같은 24 px 구간의 왼쪽·중앙·오른쪽 폭을 비교](images/ocr-comparisons/cylinder-edge-measurements.png)

[0% 표시 원본](images/ocr-curve/stretch-guides-0.png) · [50% 표시 원본](images/ocr-curve/stretch-guides-50.png) · [완료 표시 원본](images/ocr-curve/stretch-guides-100.png)

**좌우가 펴지는 움직임**

![보정 전부터 완료까지 같은 중심축을 기준으로 9단계에 걸쳐 좌우가 넓어지는 이미지](images/ocr-curve/cylinder-stretch.gif)

### 실제 변환에 사용한 OpenCV 코드

새 이미지의 가로 칸마다 원통 각도 `θ`를 등간격으로 배치하고, 원본에서 가져올 위치를 `x = 중심축 + 반경 × sin(θ)`로 역산했다. 세로는 같은 행을 가리킨다. `cv2.remap`이 원본의 소수 픽셀 위치를 3차 보간으로 읽는다.

아래 코드는 이 문서가 있는 `docs/`에서 같은 원본과 좌표로 실행할 수 있다.

```python
from math import ceil

import cv2
import numpy as np

image = cv2.imread("images/ocr-curve/monster-photo.png")
left, top, right, bottom = 370, 513, 737, 809
crop = image[top:bottom, left:right]
axis, radius = 548.0, 214.0

# 파이썬 슬라이스의 오른쪽 끝은 제외되므로 마지막 열은 x=736이다.
ends = (np.array([left, right - 1], dtype=float) - axis) / radius
theta_min, theta_max = np.arcsin(ends)
width = ceil(radius * (theta_max - theta_min)) + 1
theta = np.linspace(theta_min, theta_max, width)
source_x = axis + radius * np.sin(theta)

height = bottom - top
map_x = np.broadcast_to((source_x - left).astype(np.float32), (height, width)).copy()
map_y = np.broadcast_to(np.arange(height, dtype=np.float32)[:, None], (height, width)).copy()
unwarped = cv2.remap(crop, map_x, map_y, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
```

이 코드로 얻은 441 × 296 px는 당시 저장한 곡면 보정 결과와 픽셀 단위로 일치했다. 보정은 가로 위치만 바꾸므로 캔 표면의 세로 휨과 오른쪽 끝의 흐릿한 획은 이미지에 남아 있다.

## 3. 편 이미지 위에서 창을 왼쪽부터 이동한다

곡면을 편 441px 폭에서 약 55%인 **243px**를 한 번에 자른다. 높이 296px는 유지한다. 창을 **99px씩** 이동시켜 인접한 창끼리 **144px**를 겹치게 했다. 각 창을 OpenCV `INTER_CUBIC`으로 가로·세로 2배 확대해 **486 × 592 px** PNG로 만든 뒤 한국어 PP-OCRv5에 넘겼다.

실제 코드는 잘라낸 라벨의 너비로 창 폭과 개수를 계산한 뒤, 시작점을 왼쪽 끝과 오른쪽 끝 사이에 등간격으로 둔다. 곡면 보정 전후 모두 같은 계산을 사용했다.

```python
window = max(2, round(width * 0.55))
count = ceil((width - window) / (window * 0.67)) + 1
starts = np.rint(np.linspace(0, width - window, count)).astype(int)
ocr_inputs = []
for start in starts:
    pixels = unwarped[:, start:start + window]
    ocr_inputs.append(cv2.resize(pixels, (2 * window, 2 * height), interpolation=cv2.INTER_CUBIC))
```

![같은 곡면 보정 이미지에서 왼쪽, 가운데, 오른쪽 창이 겹치는 범위](images/ocr-curve/sliding-overlap.png)

**슬라이딩 창이 이동하는 움직임**

![441픽셀 라벨을 따라 선택 영역이 왼쪽에서 오른쪽으로 이동하는 3단계 영상](images/ocr-curve/sliding-sweep.gif)

### 창 1 · 왼쪽 x=[0, 243)

![왼쪽 창의 위치, 2배 이미지, 검출 박스](images/ocr-comparisons/sliding-window-1-detail.png)

[자른 위치](images/ocr-curve/window-1-position.png) · [OCR 입력 원본](images/ocr-curve/window-1-ocr-input.png) · [검출 박스 원본](images/ocr-curve/window-1-detections.png)

빨간색으로 표시한 두 줄의 실제 OCR 결과다. 신뢰도는 줄 단위 값이다.

| 판독문 | 신뢰도 |
| --- | ---: |
| `에스테르검,구연산,안식향산나트름` | 0.953 |
| `소브산칼륨(보존료), 수크랄로스(감미료` | 0.905 |

### 창 2 · 가운데 x=[99, 342)

![가운데 창의 위치, 2배 이미지, 검출 박스](images/ocr-comparisons/sliding-window-2-detail.png)

[자른 위치](images/ocr-curve/window-2-position.png) · [OCR 입력 원본](images/ocr-curve/window-2-ocr-input.png) · [검출 박스 원본](images/ocr-curve/window-2-detections.png)

| 판독문 | 신뢰도 |
| --- | ---: |
| `니코틴산아미드,판토텐산칼슘,정제소금` | 0.993 |
| `존료), 수크랄로스(감미료)차추출물(녹차)` | 0.891 |

### 창 3 · 오른쪽 x=[198, 441)

![오른쪽 창의 위치, 2배 이미지, 검출 박스](images/ocr-comparisons/sliding-window-3-detail.png)

[자른 위치](images/ocr-curve/window-3-position.png) · [OCR 입력 원본](images/ocr-curve/window-3-ocr-input.png) · [검출 박스 원본](images/ocr-curve/window-3-detections.png)

| 판독문 | 신뢰도 |
| --- | ---: |
| `판토텐산칼슘,정제소금,과라나추출분물` | 0.942 |
| `대두(레몬에이드향) 함유` | 0.838 |

오른쪽 끝의 `과라나추출분말`은 창 3에서도 `과라나추출분물`로 읽혔다. 아래쪽 직접 함유 띠는 창 2에서 `대두(레몬에이`까지 보였고, 오른쪽을 포함한 창 3에서는 `대두(레몬에이드향) 함유` 전체가 읽혔다.

### 세 창에서 나온 OCR 원문 31줄

**창 1**

```text
line_0001  0.860  원자료명정제수,어리스리톨감미
line_0002  0.933  울트라타우린,니코틴산아미드,판토텐
line_0003  0.795  이노시톨,비타민 Bg 염산염,비타민
line_0004  0.916  구연산,레몬에이드향 타입 에멀전
line_0005  0.953  에스테르검,구연산,안식향산나트름
line_0006  0.930  시트론레몬향, 시트러스향), 인삼추출
line_0007  0.905  소브산칼륨(보존료), 수크랄로스(감미료
line_0008  0.848  (보존료,카페인(향미증진제),아세설품
line_0009  0.940  [정제수,식용색소황색제 4 호착색료]
line_0010  0.938  구연산,안식향산나트륨(보존료)]
```

**창 2**

```text
line_0001  0.915  제수,에리스리톨(감미료)이산화탄소
line_0002  0.993  니코틴산아미드,판토텐산칼슘,정제소금
line_0003  0.902  타민 Bg 염산염,비타민 B12 제제(비타민
line_0004  0.845  이드향 타입 에멀전 [정제수,아라비아
line_0005  0.974  연산,안식향산나트름(보존료),합성향료
line_0006  0.952  시트러스향),인삼추출물, 구연산삼나트
line_0007  0.891  존료), 수크랄로스(감미료)차추출물(녹차)
line_0008  0.833  인 (향미증진제), 아세설팔칼륨(감미료),열
line_0009  0.881  색소황색제4 회(착색료),식용색소황색저
line_0010  0.927  산나트륨(보존료)]
line_0011  0.923  대두(레몬에이
```

**창 3**

```text
line_0001  0.862  (감미료),이산화탄소,몬스터 크리아
line_0002  0.942  판토텐산칼슘,정제소금,과라나추출분물
line_0003  0.918  비타민 B12 제제(비타민 B12, 댁스트린
line_0004  0.849  멀전 [정제수,아라비아검,천연레온행
line_0005  0.912  트룸(보존료),합성향료(레몬에이드
line_0006  0.859  삼추출물, 구연산삼나트름, L카르니
line_0007  0.886  (감미료),차추출물(녹차), 안식향산나트
line_0008  0.784  아세설팔칼륨(감미료) 열로우칼라술루
line_0009  0.822  (착색료),식용색소황색제 5 회작색
line_0010  0.838  대두(레몬에이드향) 함유
```

## 4. 창에서 찾은 위치를 원본 사진으로 되돌린다

창의 2배 이미지에서 나온 박스는 먼저 확대를 역으로 적용한다. 가로는 창을 자를 때 기억한 `source_x`의 해당 구간에서 보간해 찾고, 세로는 크롭의 시작 y=513을 더한다. 그림에 표시한 빨강·청록·파랑은 각각 창 1·2·3에서 위에 발췌한 두 줄의 실제 검출 좌표다.

![세 개의 확대 창에서 검출한 줄을 같은 원본 라벨에 돌려놓은 결과](images/ocr-curve/windows-mapped-to-original.png)

예를 들어 창 2의 `판토텐산칼슘`이 포함된 줄은 원본 `[442, 549, 667, 579]`로, 창 3의 `대두` 띠는 원본 `[564, 768, 723, 808]`로 돌아간다. 창 2와 창 3에서 모두 읽은 `판토텐산칼슘`은 이름 집계에서 한 번 센다.

### 곡면을 펴지 않은 대조 실험

같은 잘라낸 영역에서 곡면 변환 없이도 2배 창 3개를 읽었다. 이때 한 창의 크기는 202 × 296 px, 확대 입력은 404 × 592 px였다.

![곡면 보정 없이 자른 왼쪽·가운데·오른쪽 2배 OCR 입력 비교](images/ocr-comparisons/flat-window-inputs.png)

[창 1 입력 원본](images/ocr-curve/flat-window-1-ocr-input.png) · [창 2 입력 원본](images/ocr-curve/flat-window-2-ocr-input.png) · [창 3 입력 원본](images/ocr-curve/flat-window-3-ocr-input.png)

| 입력 조건 | 포장에서 확인한 34개 중 OCR에서 읽힌 이름 | 품목제조보고 원재료 사전으로 보정한 후 |
| --- | ---: | ---: |
| 원본 전체 사진 | 17 / 34 | 22 / 34 |
| 자른 영역 전체 | 18 / 34 | 22 / 34 |
| 자른 영역 전체를 곡면 보정 | 19 / 34 | 23 / 34 |
| 자른 영역에서 창 3개를 각각 2배 확대 | 23 / 34 | 24 / 34 |
| 곡면 보정 후 창 3개를 각각 2배 확대 | 24 / 34 | 24 / 34 |

창 비교는 한 창 안에서 완전한 이름이 읽히면 이름 목록에 한 번 담았다. 직접 함유 띠는 원재료명 집계에서 제외했다. 곡면 보정 후 창까지 적용하면 OCR에서 완전한 이름이 하나 더 나왔고, 사전 보정 후 이름 수는 두 창 조건 모두 24개였다. 사전은 **식품안전나라 데이터활용서비스의 「식품(첨가물)품목제조보고(원재료)」 전체 CSV**로 만들었다. 캔 중심과 반경은 이 사진 한 장에서 수동으로 추정한 값이다. [식품안전나라 자료 상세 및 CSV 다운로드](https://www.foodsafetykorea.go.kr/api/openApiInfo.do?menu_grp=MENU_GRP31&menu_no=661&show_cnt=10&start_idx=1&svc_no=C002)

## 5. 단어 창을 가로로 더 늘리는 재판독

같은 원본 사진의 11월 30일 자동 재판독에서는 긴 줄에서 `에스테르검`이 있는 작은 창을 찾고, 줄의 기울기에 맞춘 사각형을 정면으로 정렬했다. 아래는 사각 정렬, 2배 확대, 가로 추가 확대를 각각 OpenCV로 적용한 실제 중간 이미지다. 원통 보정은 위치에 따라 가로 배율이 달라지고, 여기서 사용한 추가 확대는 **작은 창 전체의 가로에 1.67배**를 적용한다.

![포장에서 에스테르검을 잘라낸 위치](images/ocr-cases/monster-ester-source.png)

![사각 정렬 49 × 32 px, 2배 확대 98 × 64 px, 가로 1.67배 추가 164 × 64 px 비교](images/ocr-comparisons/word-window-preparation.png)

[사각 정렬 원본](images/ocr-curve/ester-rectified.png) · [가로 확대 전 2배 원본](images/ocr-curve/ester-2x-before-extra-width.png) · [가로 확대 후 입력 원본](images/ocr-cases/monster-ester-2x.png)

![2배 에스테르검 0.850 채택, 3배 에스터르검 0.851, 4배 에스터르검 0.859](images/ocr-comparisons/word-retry-2x-3x-4x.png)

[2배 입력 원본](images/ocr-cases/monster-ester-2x.png) · [3배 입력 원본](images/ocr-cases/monster-ester-3x.png) · [4배 입력 원본](images/ocr-cases/monster-ester-4x.png)

2배 결과의 사전 정확 일치와 3·4배 결과의 같은 위치·유사 자모를 근거로 최종 `ingredients`에 `에스테르검`을 넣었다. 이 자동 재판독의 분석 JSON과 그래놀라, 맥심, 식빵의 실제 결과는 [성분표 OCR 개발 기록](OCR_DEVELOPMENT.md)에서 이어서 볼 수 있다.

### 비교를 재현한 범위

- 2026년 11월 16일 몬스터 촬영 원본과 1차 검출 범위를 사용했다. 보정 전후 이미지는 당시 저장본과 픽셀 단위로 일치했다.
- 2026년 12월 7일 두 조건의 창을 총 여섯 번 다시 OCR했다. 당시 판독문과 원본 좌표가 모두 일치했다. 이 문서의 창별 OCR 원문은 11월 16일 기록을 옮겼다.
- 단어 재판독은 같은 원본 사진을 사용한 2026년 11월 30일 자동 재판독의 2·3·4배 결과를 비교했다.
