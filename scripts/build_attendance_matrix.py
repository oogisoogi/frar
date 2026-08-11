#!/usr/bin/env python3
"""build_attendance_matrix.py — 출석 매트릭스 로컬 산출물 생성 CLI (1차·읽기전용).

명단(디모데 3교구 .xls) × 출석(live church.db) → csv + md 로 data/attendance/ 에 쓴다.

★절대경계(D-13 로컬전용·타협불가):
  · DB 는 **읽기 전용**으로 연다(file:...?mode=ro). 생체 테이블 미접근.
  · 산출물 = 이름·교구·목장·직분·O/검수대기 만. 임베딩·사진·생체 0.
  · **네트워크 전송 0**. 로컬 파일 쓰기만.
  · 거짓확정 0: O = auto + manual_confirmed 만. pending=검수대기. 잠정풀=주차별 집계.

사용: .venv/bin/python scripts/build_attendance_matrix.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402
from app.services import attendance_matrix as am  # noqa: E402
from app.services.enrollment import parse_dimothe_html  # noqa: E402

_INTAKE = _ROOT / "data" / "photos_intake"
_ROSTER_FILES = {
    "사랑교구": _INTAKE / "사랑교구" / "사랑교구목록_260615.xls",
    "믿음교구": _INTAKE / "믿음교구" / "믿음교구목록_260615.xls",
    "소망교구": _INTAKE / "소망교구" / "소망교구목록_260615.xls",
}


def load_roster() -> list:
    """디모데 3교구 .xls 를 parse_dimothe_html(1단계 재사용)로 읽어 495 명단을 만든다."""
    roster: list = []
    for dept, path in _ROSTER_FILES.items():
        if not path.exists():
            raise FileNotFoundError(f"명단 파일 없음: {path}")
        roster.extend(parse_dimothe_html(path.read_text(encoding="utf-8"), dept_hint=dept))
    return roster


def main() -> int:
    roster = load_roster()

    # ★읽기 전용 연결(mode=ro) — 쓰기 불가가 OS/SQLite 차원에서 강제됨.
    db_uri = f"file:{config.DB_PATH}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        days = am.service_days(conn)  # 동적 주차 라벨(YYMMDD) — services.date 단일출처
        state = am.fetch_attendance_state(conn)
    finally:
        conn.close()

    rows = am.build_rows(roster, state, days)
    summary = am.summarize(rows, state, days)

    out_dir = Path(config.DATA_DIR) / "attendance"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "notion-seed-2026-06-15.csv"
    md_path = out_dir / "출석매트릭스-2026-06-15.md"
    json_path = out_dir / "notion-seed-summary.json"
    csv_path.write_text(am.render_csv(rows, days), encoding="utf-8")
    md_path.write_text(am.render_md(rows, summary), encoding="utf-8")
    # 요약 json(카운트만 — 생체·PII 0): Notion 노트(미확인 잠정 집계) 등 소비.
    json_path.write_text(
        json.dumps(
            {
                "roster_total": summary["roster_total"],
                "day_labels": summary["day_labels"],
                "confirmed_by_day": summary["confirmed_by_day"],
                "pending_by_day": summary["pending_by_day"],
                "provisional_pool": summary["provisional_pool"],
            },
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )

    # 콘솔 요약(생체 0·이름/집계만).
    print("=== 출석 매트릭스 생성 완료(로컬·읽기전용·전송0) ===")
    print(f"명단 총원: {summary['roster_total']}")
    for d in summary["day_labels"]:
        print(
            f"{d}: 확정 {summary['confirmed_by_day'][d]} · "
            f"검수대기(명단) {summary['pending_by_day'][d]} · "
            f"미확인 잠정 {summary['provisional_pool'][d]}명"
        )
    print(f"csv: {csv_path}")
    print(f"md : {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
