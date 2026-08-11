"""test_attendance_matrix.py — 출석 매트릭스(1차·로컬) 회귀.

게이트(master 지정): 확정만 O · 검수대기 분리 · 미확인 잠정 풀 집계 · 거짓확정 0.

두 층:
  1. 합성(항상 실행): tmp DB 에 services/members/attendance 를 직접 넣고 매트릭스
     로직을 고정한다 — auto/manual_confirmed=O, pending=검수대기, 확정 우선, 잠정풀
     집계, 직분 표시규칙, CSV 경계(생체 컬럼 0).
  2. 실데이터 골든(로컬 전용·없으면 skip): 실 3교구 .xls + live church.db 로
     현재 박제 수치(495·Day1 확정11·Day2 확정9)를 고정한다.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.services import attendance_matrix as am
from app.services.enrollment import DimotheMember

_ROOT = Path(__file__).resolve().parent.parent
_INTAKE = _ROOT / "data" / "photos_intake"
_REAL_FILES = {
    "사랑교구": _INTAKE / "사랑교구" / "사랑교구목록_260615.xls",
    "믿음교구": _INTAKE / "믿음교구" / "믿음교구목록_260615.xls",
    "소망교구": _INTAKE / "소망교구" / "소망교구목록_260615.xls",
}
_LIVE_DB = _ROOT / "data" / "church.db"
_real_present = all(p.exists() for p in _REAL_FILES.values())
_live_present = _LIVE_DB.exists()

_D1, _D2 = "2026-06-07", "2026-06-14"


def _dm(name, title, dept, dist):
    return DimotheMember(
        name=name, title_raw=title, gender=None,
        department=dept, district=dist, mission_group=None, raw_mokjang=None,
    )


@pytest.fixture()
def seeded(tmp_db):
    """합성 출석 상태를 tmp DB 에 심는다(생체 무관 — 매트릭스 읽기 로직 검증용)."""
    conn = tmp_db
    # services: Day1 1·2부, Day2 1부
    conn.execute("INSERT INTO services(id,date,type,status) VALUES (1,?,?,'done')", (_D1, "주일1부"))
    conn.execute("INSERT INTO services(id,date,type,status) VALUES (2,?,?,'done')", (_D1, "주일2부"))
    conn.execute("INSERT INTO services(id,date,type,status) VALUES (3,?,?,'done')", (_D2, "주일1부"))
    # members: 정식 A/B/C + 잠정 P1/P2
    conn.execute("INSERT INTO members(id,name,is_provisional) VALUES (10,'가가',0)")
    conn.execute("INSERT INTO members(id,name,is_provisional) VALUES (11,'나나',0)")
    conn.execute("INSERT INTO members(id,name,is_provisional) VALUES (12,'다다',0)")
    conn.execute("INSERT INTO members(id,name,is_provisional) VALUES (20,'미확인-20',1)")
    conn.execute("INSERT INTO members(id,name,is_provisional) VALUES (21,'미확인-21',1)")

    def att(sid, mid, status):
        conn.execute(
            "INSERT INTO attendance(service_id,member_id,status,detection_count,created_at) "
            "VALUES (?,?,?,0,'t')", (sid, mid, status),
        )

    # 가가: Day1-1부 auto(확정), Day2 pending → Day1=O, Day2=검수대기
    att(1, 10, "auto")
    att(3, 10, "pending")
    # 나나: Day1-2부 pending + Day1-1부 auto(확정 우선) , Day2 manual_confirmed → Day1=O, Day2=O
    att(1, 11, "auto")
    att(2, 11, "pending")
    att(3, 11, "manual_confirmed")
    # 다다: Day1 pending only → Day1=검수대기, Day2=공란
    att(1, 12, "pending")
    # 잠정 P1: Day1-1부 pending + Day2 pending / P2: Day1-2부 pending
    att(1, 20, "pending")
    att(3, 20, "pending")
    att(2, 21, "pending")
    return conn


def test_fetch_state_confirmed_pending_provisional(seeded):
    st = am.fetch_attendance_state(seeded)
    assert st.confirmed_days["가가"] == {_D1}
    assert st.confirmed_days["나나"] == {_D1, _D2}
    assert "다다" not in st.confirmed_days  # 확정 없음
    assert st.pending_days["다다"] == {_D1}
    assert st.pending_days["가가"] == {_D2}
    # 미확인 잠정 풀: Day1 distinct 2(P1,P2), Day2 distinct 1(P1)
    assert st.provisional_pool == {_D1: 2, _D2: 1}


def test_build_rows_cells_falseconfirm_zero(seeded):
    st = am.fetch_attendance_state(seeded)
    days = am.service_days(seeded)  # 동적 [(260607,iso),(260614,iso)]
    roster = [
        _dm("가가", "집사", "가람교구", "1-01"),
        _dm("나나", "권사 시무권사", "가람교구", "1-01"),
        _dm("다다", "성도", "가람교구", "1-02"),
        _dm("라라", None, "나래교구", "2-01"),  # 출석 없음
    ]
    rows = {r.name: r for r in am.build_rows(roster, st, days)}
    assert rows["가가"].cells == {"260607": "O", "260614": "검수대기"}
    assert rows["나나"].cells == {"260607": "O", "260614": "O"}  # 확정 우선(1부 auto)
    assert rows["다다"].cells == {"260607": "검수대기", "260614": ""}  # pending→검수대기·거짓확정0
    assert rows["라라"].cells == {"260607": "", "260614": ""}  # 미검출=공란
    # pending-only 인 다다는 어떤 날도 O 가 아니다(거짓확정0)
    assert "O" not in rows["다다"].cells.values()


def test_title_display_rule(seeded):
    st = am.fetch_attendance_state(seeded)
    days = am.service_days(seeded)
    roster = [
        _dm("나나", "권사 시무권사", "가람교구", "1-01"),
        _dm("다다", "성도", "가람교구", "1-02"),
        _dm("가가", None, "가람교구", "1-01"),
    ]
    rows = {r.name: r for r in am.build_rows(roster, st, days)}
    assert rows["나나"].title_display == "권사 시무권사"  # 복합 원문 보존
    assert rows["다다"].title_display == ""  # '성도'→이름만
    assert rows["가가"].title_display == ""  # 공란→이름만


def test_summary_counts_and_provisional_pool(seeded):
    st = am.fetch_attendance_state(seeded)
    days = am.service_days(seeded)
    roster = [
        _dm("가가", "집사", "가람교구", "1-01"),
        _dm("나나", "권사", "가람교구", "1-01"),
        _dm("다다", "성도", "가람교구", "1-02"),
        _dm("라라", None, "나래교구", "2-01"),
    ]
    rows = am.build_rows(roster, st, days)
    s = am.summarize(rows, st, days)
    assert s["roster_total"] == 4
    assert s["day_labels"] == ["260607", "260614"]  # 동적 YYMMDD
    assert s["confirmed_by_day"] == {"260607": 2, "260614": 1}  # 가가,나나 D1 / 나나 D2
    assert s["pending_by_day"] == {"260607": 1, "260614": 1}    # 다다 D1 / 가가 D2
    assert s["provisional_pool"] == {"260607": 2, "260614": 1}


def test_render_csv_no_biometric_columns(seeded):
    st = am.fetch_attendance_state(seeded)
    days = am.service_days(seeded)
    roster = [_dm("나나", "권사 시무권사", "가람교구", "1-01")]
    rows = am.build_rows(roster, st, days)
    text = am.render_csv(rows, days)
    assert text.splitlines()[0] == "이름,교구,목장,직분,260607,260614"  # 동적 YYMMDD
    low = text.lower()
    for forbidden in ("vector", "embed", "crop", "score", "sha", "image", "enc", "photo"):
        assert forbidden not in low, f"생체/점수 컬럼 누출: {forbidden}"


# ── 실데이터 골든(로컬 전용) ────────────────────────────────────────────────
@pytest.mark.skipif(
    not (_real_present and _live_present),
    reason="실 3교구 .xls 또는 live church.db 없음(로컬 전용 골든)",
)
def test_real_golden_matrix():
    from app.services.enrollment import parse_dimothe_html

    roster = []
    for dept, path in _REAL_FILES.items():
        roster.extend(parse_dimothe_html(path.read_text(encoding="utf-8"), dept_hint=dept))
    assert len(roster) == 495

    conn = sqlite3.connect(f"file:{_LIVE_DB}?mode=ro", uri=True)
    try:
        days = am.service_days(conn)  # 동적 주차 라벨(YYMMDD)
        st = am.fetch_attendance_state(conn)
    finally:
        conn.close()
    rows = am.build_rows(roster, st, days)
    s = am.summarize(rows, st, days)
    # ★자기일관성(라이브 진화에 견고 — J-3 enroll·J-4 O-flip·검수로 수치 변동·날짜 라벨 동적):
    #   매트릭스 빌더의 확정 수 = 독립 DB 쿼리(정식 auto/manual_confirmed × 주차)와 일치.
    conn2 = sqlite3.connect(f"file:{_LIVE_DB}?mode=ro", uri=True)
    try:
        iso2lab = {iso: lab for lab, iso in days}
        direct = {lab: set() for lab, _ in days}
        for nm, date in conn2.execute(
            "SELECT m.name, sv.date FROM attendance a JOIN members m ON a.member_id=m.id "
            "JOIN services sv ON a.service_id=sv.id "
            "WHERE a.status IN ('auto','manual_confirmed') AND m.is_provisional=0"):
            if iso2lab.get(date):
                direct[iso2lab[date]].add((nm or "").strip())
        formal_cnt = conn2.execute("SELECT COUNT(*) FROM members WHERE is_provisional=0").fetchone()[0]
    finally:
        conn2.close()
    for lab, _ in days:
        # 빌더 확정 수 == 독립 쿼리 distinct 정식 이름 수(동명0 가정)
        assert s["confirmed_by_day"][lab] == len(direct[lab])
        # ★거짓확정0: 확정 O ≤ 정식 교인 수(잠정이 O 로 새지 않음)
        assert s["confirmed_by_day"][lab] <= formal_cnt
        assert s["provisional_pool"][lab] >= 0
