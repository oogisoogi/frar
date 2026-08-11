# Phase 0 벤치마크 키트 — 교회 출석 자동 확인 시스템

이번 주일 예배 영상을 받으면 **이 키트로 우리 교회 카메라 환경이 충분한지 실측**합니다.
결과에 따라 엔진·임계값·카메라 개선 여부를 결정합니다 (PRD v0.4 Phase 0).

---

## 1. 설치 (Mac / Windows 공통, 최초 1회)

### 1-1. Python 확인
- **Mac**: 터미널에서 `python3 --version` → 3.10 이상이면 OK
- **Windows**: https://python.org 에서 설치. 설치 시 **"Add Python to PATH" 반드시 체크**

### 1-2. 가상환경 + 라이브러리
폴더를 원하는 위치에 두고, 그 폴더에서:

**Mac (터미널)**
```bash
cd attendance_phase0
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**Windows (명령 프롬프트)**
```bat
cd attendance_phase0
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

> 설치되는 것은 `opencv-python`, `numpy` 단 두 개. 컴파일러·GPU 불필요.

### 1-3. 모델 다운로드 (약 37MB)
```bash
python download_models.py
```
실패 시 안내되는 주소를 브라우저로 열어 직접 받아 `models/` 폴더에 넣으면 됩니다.

---

## 2. 주일에 할 일

### 2-1. 벤치마크 실행 (필수, 약 10~30분)
예배 영상 파일을 이 폴더에 복사한 뒤:
```bash
python benchmark.py --video 주일1부.mp4
```

끝나면 `benchmark_out/` 폴더에:
- **report.txt** — 핵심 리포트
- **annotated_frames/** — 검출 결과가 박스로 표시된 프레임 (육안 확인)
- **per_frame.csv** — 상세 데이터

### 2-2. 리포트에서 볼 것 한 가지 ★
**"인식 가능 비율(48px+)"** 이 숫자가 모든 것을 결정합니다.
- **60% 이상** → 현재 카메라로 진행. 바로 Phase 1 개발 착수
- **30~60%** → 진행 가능하나 뒷좌석 검수 비중 높아짐. 카메라 줌/위치 조정 검토
- **30% 미만** → 개발 전에 카메라 환경 개선 필요

`annotated_frames/` 이미지는 **본인 PC에서만 열어** **초록 박스(인식 가능) / 주황(불안정) / 빨강(어려움)** 분포를 눈으로 확인하세요(외부 전송·공유 금지 — D-13). 뒷좌석이 전부 빨강이면 그 구역은 자동화가 안 되는 구역입니다.

### 2-3. 매칭 예비 테스트 (선택, 3040교구 자원자 5~10명)
자원자 사진을 이렇게 준비:
```
photos/
  김철수/  1.jpg 2.jpg 3.jpg
  이영희/  1.jpg 2.jpg
```
실행:
```bash
python match_test.py --photos photos --video 주일1부.mp4
```
실제 출석한 자원자가 "검출 3회 이상"으로 나오면 파이프라인이 실전에서 작동한다는 뜻입니다.

---

## 3. 결과 공유 (비식별 수치만 — 얼굴 이미지 외부전송 금지)
`benchmark_out/`의 **`report.txt`(핵심 리포트)와 `per_frame.csv`(비식별 수치)만** Claude에게 공유해 주세요.
그 실측치로 Phase 1(코어 엔진 + 등록 모듈) 개발에 바로 들어갑니다.

> ⚠️ **`annotated_frames/`(회중 얼굴이 담긴 이미지)는 외부로 전송·공유하지 마세요 — D-13(얼굴 이미지 산출물 외부전송 금지).** 얼굴 박스 분포 확인은 **본인 PC에서 육안으로만** 합니다(아래 2-2). 공유가 필요한 정보는 report.txt의 "인식 가능 비율(48px+)" 수치로 충분합니다.

---

## 파일 구성
| 파일 | 역할 |
|---|---|
| `face_engine.py` | FaceEngine 추상화 + OpenCV YuNet/SFace 구현 (본 시스템에 그대로 사용) |
| `download_models.py` | 모델 다운로드 (Apache 2.0, OpenCV Zoo) |
| `benchmark.py` | 카메라 환경 실측 |
| `match_test.py` | 자원자 매칭 예비 테스트 |
| `requirements.txt` | 의존성 (opencv-python, numpy) |

## 참고
- 디모데 교적 연동: 교인 명단은 디모데의 **엑셀 출력** 기능으로 내보내기 → Phase 3 등록 모듈에서 가져오기. **교적 사진의 일괄 내보내기 가능 여부는 디모데(스데반정보, 02-393-7133)에 확인 필요** — 안 되면 사진은 별도 수집.
- 개인정보: 이 키트의 모든 처리는 로컬에서만 이루어지며, 어떤 데이터도 외부로 전송되지 않습니다.
