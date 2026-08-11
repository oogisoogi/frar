"""
match_test.py — 매칭 예비 테스트 (선택, 자원자 5~10명)
교구 자원자의 사진을 등록하고 예배 영상에서 실제로 매칭되는지 확인.
임계값 감을 잡기 위한 Phase 0 도구이며, 본 시스템의 축소판.

준비:
  photos/
    김철수/ 1.jpg 2.jpg 3.jpg   ← 폴더명 = 이름, 교인당 3~5장
    이영희/ ...

사용:
  python match_test.py --photos photos --video 예배영상.mp4
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from face_engine import OpenCVEngine, iter_video_frames

IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp"}


def enroll(engine: OpenCVEngine, photos_dir: Path) -> dict[str, list[np.ndarray]]:
    gallery: dict[str, list[np.ndarray]] = {}
    for person_dir in sorted(p for p in photos_dir.iterdir() if p.is_dir()):
        embs = []
        for img_path in sorted(person_dir.iterdir()):
            if img_path.suffix.lower() not in IMG_EXT:
                continue
            img = cv2.imread(str(img_path))
            if img is None:
                print(f"  [경고] 읽기 실패: {img_path}")
                continue
            faces = engine.detect(img)
            if not faces:
                print(f"  [경고] 얼굴 미검출: {img_path}")
                continue
            largest = max(faces, key=lambda f: f.w * f.h)
            embs.append(engine.embed(img, largest))
        if embs:
            gallery[person_dir.name] = embs
            print(f"  등록: {person_dir.name} (사진 {len(embs)}장)")
        else:
            print(f"  [실패] {person_dir.name} — 사용 가능한 사진 없음")
    return gallery


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--photos", required=True, help="자원자 사진 폴더")
    ap.add_argument("--video", required=True, help="예배 영상")
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--threshold", type=float, default=0.363,
                    help="코사인 유사도 임계값 (OpenCV SFace 공식 기준 0.363)")
    args = ap.parse_args()

    engine = OpenCVEngine()
    print("=== 1단계: 자원자 등록 ===")
    gallery = enroll(engine, Path(args.photos))
    if not gallery:
        print("등록된 인원이 없습니다.")
        return

    print(f"\n=== 2단계: 영상 매칭 ({args.interval}s 간격) ===")
    hits: dict[str, list[float]] = defaultdict(list)
    n_frames = 0
    for t_sec, frame in iter_video_frames(args.video, args.interval):
        n_frames += 1
        for face in engine.detect(frame):
            if face.w < 24:   # 너무 작은 얼굴은 스킵 (속도)
                continue
            emb = engine.embed(frame, face)
            best_name, best_score = None, -1.0
            for name, embs in gallery.items():
                score = max(engine.compare(emb, g) for g in embs)
                if score > best_score:
                    best_name, best_score = name, score
            if best_score >= args.threshold:
                hits[best_name].append(best_score)
        if n_frames % 20 == 0:
            print(f"  {t_sec/60:.1f}분 처리 중... 현재 매칭된 인원 {len(hits)}명")

    print("\n=== 결과 ===")
    print(f"{'이름':<10s} {'검출횟수':>6s} {'평균유사도':>8s} {'최고':>6s}  잠정판정")
    for name in gallery:
        scores = hits.get(name, [])
        if scores:
            verdict = "자동확정 후보" if len(scores) >= 3 else "검수대기 후보"
            print(f"{name:<10s} {len(scores):>6d} {np.mean(scores):>8.3f} "
                  f"{max(scores):>6.3f}  {verdict}")
        else:
            print(f"{name:<10s} {0:>6d} {'-':>8s} {'-':>6s}  미검출 (실제 출석 여부 확인 필요)")
    print("\n해석:")
    print("- 실제 출석한 자원자가 '검출 3회 이상'이면 파이프라인 정상")
    print("- 실제 결석자가 매칭됐다면 임계값을 올려야 함 (False Positive)")
    print("- 출석했는데 미검출이면 좌석 위치·카메라 각도를 기록해 둘 것")


if __name__ == "__main__":
    main()
