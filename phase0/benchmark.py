"""
benchmark.py — Phase 0 예배 영상 벤치마크
목적: 우리 교회 카메라 환경에서 YuNet+SFace가 출석 확인에 충분한지 실측

측정 항목:
  1. 프레임당 검출 얼굴 수 (회중 커버리지)
  2. 얼굴 크기 분포 — 인식 가능 크기(48px+) 비율이 핵심 ★
  3. 처리 속도 — 1시간 영상 예상 처리 시간
  4. 검출 결과 시각화 프레임 저장 (육안 확인용)

사용:
  python benchmark.py --video 예배영상.mp4
  python benchmark.py --video 예배영상.mp4 --interval 5 --save-frames 12
"""
from __future__ import annotations

import argparse
import csv
import time
from pathlib import Path

import cv2
import numpy as np

from face_engine import OpenCVEngine, iter_video_frames, video_meta

# 얼굴 폭(px) 기준 인식 가능성 구간 (SFace 입력 112x112 기준 경험칙)
SIZE_BUCKETS = [
    ("인식 어려움 (<24px)", 0, 24),
    ("불안정 (24~48px)", 24, 48),
    ("인식 가능 (48~80px)", 48, 80),
    ("양호 (80px+)", 80, 10**6),
]


def annotate(frame, faces):
    out = frame.copy()
    for f in faces:
        color = (0, 200, 0) if f.w >= 48 else ((0, 165, 255) if f.w >= 24 else (0, 0, 255))
        cv2.rectangle(out, (f.x, f.y), (f.x + f.w, f.y + f.h), color, 2)
        cv2.putText(out, f"{f.w}px", (f.x, max(0, f.y - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, help="예배 영상 파일 경로")
    ap.add_argument("--interval", type=float, default=5.0, help="샘플링 간격(초), 기본 5")
    ap.add_argument("--save-frames", type=int, default=10, help="저장할 시각화 프레임 수")
    ap.add_argument("--max-samples", type=int, default=0, help="최대 샘플 수 (0=전체)")
    ap.add_argument("--out", default="benchmark_out", help="결과 폴더")
    ap.add_argument("--embed-test", action="store_true",
                    help="임베딩 추출 속도까지 측정 (조금 느려짐)")
    args = ap.parse_args()

    out_dir = Path(args.out)
    frames_dir = out_dir / "annotated_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    meta = video_meta(args.video)
    print(f"영상: {args.video}")
    print(f"  해상도 {meta['width']}x{meta['height']}, {meta['fps']:.1f}fps, "
          f"길이 {meta['duration_sec']/60:.1f}분")

    engine = OpenCVEngine()
    n_expected = int(meta["duration_sec"] / args.interval) if meta["duration_sec"] else 0
    save_every = max(1, n_expected // max(1, args.save_frames))

    rows = []
    all_widths: list[int] = []
    det_times, embed_times = [], []
    saved = 0

    print(f"\n{args.interval}초 간격 샘플링 시작 (예상 {n_expected}샘플)...")
    t_start = time.time()
    for i, (t_sec, frame) in enumerate(iter_video_frames(args.video, args.interval)):
        t0 = time.time()
        faces = engine.detect(frame)
        det_times.append(time.time() - t0)

        if args.embed_test and faces:
            t0 = time.time()
            for f in faces[:5]:
                engine.embed(frame, f)
            embed_times.append((time.time() - t0) / min(5, len(faces)))

        widths = [f.w for f in faces]
        all_widths.extend(widths)
        rows.append({
            "time_sec": round(t_sec, 1),
            "faces": len(faces),
            "ok_48px": sum(1 for w in widths if w >= 48),
            "widths": ";".join(map(str, sorted(widths, reverse=True))),
        })

        if i % save_every == 0 and saved < args.save_frames:
            cv2.imwrite(str(frames_dir / f"frame_{int(t_sec):05d}s.jpg"),
                        annotate(frame, faces))
            saved += 1

        if i % 20 == 0:
            print(f"  {t_sec/60:5.1f}분 지점 — 얼굴 {len(faces)}개 "
                  f"(48px+ {rows[-1]['ok_48px']}개)")
        if args.max_samples and i + 1 >= args.max_samples:
            break

    elapsed = time.time() - t_start
    n = len(rows)
    if n == 0:
        print("샘플이 없습니다. 영상 파일을 확인하세요.")
        return

    # ---- 리포트 ----
    faces_per_frame = [r["faces"] for r in rows]
    ok_per_frame = [r["ok_48px"] for r in rows]
    avg_det_ms = float(np.mean(det_times)) * 1000

    lines = []
    lines.append("=" * 56)
    lines.append("Phase 0 벤치마크 리포트")
    lines.append("=" * 56)
    lines.append(f"영상: {args.video}")
    lines.append(f"해상도 {meta['width']}x{meta['height']} / {meta['duration_sec']/60:.1f}분 / 샘플 {n}개 ({args.interval}s 간격)")
    lines.append("")
    lines.append("[1] 검출 결과")
    lines.append(f"  프레임당 평균 얼굴 수      : {np.mean(faces_per_frame):.1f} (최대 {max(faces_per_frame)})")
    lines.append(f"  프레임당 인식가능(48px+)   : {np.mean(ok_per_frame):.1f}")
    lines.append("")
    lines.append("[2] 얼굴 크기 분포 ★ 핵심 지표")
    total_faces = len(all_widths) or 1
    for label, lo, hi in SIZE_BUCKETS:
        c = sum(1 for w in all_widths if lo <= w < hi)
        bar = "#" * int(40 * c / total_faces)
        lines.append(f"  {label:<22s} {c:6d} ({100*c/total_faces:4.1f}%) {bar}")
    ok_ratio = sum(1 for w in all_widths if w >= 48) / total_faces
    lines.append(f"  → 인식 가능 비율(48px+): {ok_ratio*100:.1f}%")
    lines.append("")
    lines.append("[3] 처리 속도")
    lines.append(f"  검출 속도: 프레임당 {avg_det_ms:.0f}ms")
    if embed_times:
        lines.append(f"  임베딩 속도: 얼굴당 {np.mean(embed_times)*1000:.0f}ms")
    est = (meta["duration_sec"] / args.interval) * (np.mean(det_times) +
          (np.mean(embed_times) * np.mean(faces_per_frame) if embed_times else 0))
    lines.append(f"  이 영상 전체 처리 예상: {est/60:.0f}분  (영상 길이의 {est/max(meta['duration_sec'],1):.1f}배)")
    lines.append(f"  벤치마크 소요: {elapsed/60:.1f}분")
    lines.append("")
    lines.append("[4] 판정 가이드")
    if ok_ratio >= 0.6:
        lines.append("  ✅ 인식 가능 비율 양호 — 현재 카메라로 진행 가능")
    elif ok_ratio >= 0.3:
        lines.append("  ⚠️ 인식 가능 비율 보통 — 앞좌석 위주 자동화 + 뒷좌석 검수 비중 증가 예상")
        lines.append("     개선: 카메라 줌/위치 조정, 4K 업그레이드, 보조 카메라 검토")
    else:
        lines.append("  ❌ 인식 가능 비율 낮음 — 카메라 환경 개선이 선행되어야 함")
    lines.append("")
    lines.append(f"시각화 프레임 {saved}장: {frames_dir}/ (육안으로 누락 여부 확인)")

    report = "\n".join(lines)
    print("\n" + report)
    (out_dir / "report.txt").write_text(report, encoding="utf-8")
    with open(out_dir / "per_frame.csv", "w", newline="", encoding="utf-8-sig") as fp:
        w = csv.DictWriter(fp, fieldnames=["time_sec", "faces", "ok_48px", "widths"])
        w.writeheader()
        w.writerows(rows)
    print(f"\n저장 완료: {out_dir}/report.txt, per_frame.csv")


if __name__ == "__main__":
    main()
