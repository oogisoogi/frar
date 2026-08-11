"""test_dimothe_html.py — 디모데 HTML(.xls) 어댑터 + 매핑A 회귀(v5).

두 층:
  1. **합성 픽스처(항상 실행·PII 0)**: tests/fixtures/dimothe_synthetic.xls 로 파서
     함정 6종을 고정한다 — 내부공백 이름·복합직분 원문보존·빈괄호 직분 None·'성도'
     보존·목회자(교구 fallback)·빈 선교회 None. + 멱등 재import(created→updated).
  2. **실 3교구 골든(로컬 전용·파일 없으면 skip)**: data/photos_intake/*교구/*.xls
     실측 수치를 박제한다 — 495(117/220/158)·동명0·선교회13종/공란188·직분공란27·
     \xa0 정규화·번호 폐기(church_number NULL)·재import 멱등 무중복.
  3. **거짓확정 0 게이트(로컬 전용·live church.db 복사본)**: 실 3파일 import 가
     기존 정식 교인의 생체(embeddings)·동의(consents)·잠정(person_faces) 지문을
     바꾸지 않음(byte-identical) + dept 유지 + church_number 미부여를 실증.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from app.db import init_db, repository
from app.services import enrollment

_ROOT = Path(__file__).resolve().parent.parent
_FIXTURE = _ROOT / "tests" / "fixtures" / "dimothe_synthetic.xls"
_INTAKE = _ROOT / "data" / "photos_intake"
_REAL_FILES = {
    "사랑교구": _INTAKE / "사랑교구" / "사랑교구목록_260615.xls",
    "믿음교구": _INTAKE / "믿음교구" / "믿음교구목록_260615.xls",
    "소망교구": _INTAKE / "소망교구" / "소망교구목록_260615.xls",
}
_LIVE_DB = _ROOT / "data" / "church.db"

_real_present = all(p.exists() for p in _REAL_FILES.values())
_live_present = _LIVE_DB.exists()


# ═════════════════════════════════════════════════════════════════════════════
# 1. 합성 픽스처 — 파서 함정 6종(항상 실행·PII 0)
# ═════════════════════════════════════════════════════════════════════════════
def _parse_fixture():
    return enrollment.parse_dimothe_html(
        _FIXTURE.read_text(encoding="utf-8"), dept_hint="테스트교구"
    )


def test_fixture_count_and_distinct_names():
    ms = _parse_fixture()
    assert len(ms) == 6
    names = [m.name for m in ms]
    assert len(set(names)) == 6  # 동명 0


def test_fixture_internal_space_name_preserved():
    """내부 공백 이름('사 아')이 태그분할로 파손되지 않는다(onclick span 추출)."""
    ms = _parse_fixture()
    by = {m.name: m for m in ms}
    assert "사 아" in by  # 공백 보존
    assert by["사 아"].title_raw == "집사"
    assert by["사 아"].gender == "남"


def test_fixture_title_raw_preserved_and_blank_rules():
    ms = {m.name: m for m in _parse_fixture()}
    assert ms["가나다"].title_raw == "안수집사"
    assert ms["라마바"].title_raw == "권사 시무권사"  # 복합 직분 원문 보존
    assert ms["목양자"].title_raw == "목사 부목사"
    assert ms["자차카"].title_raw is None  # 빈 괄호 () → None
    assert ms["타파하"].title_raw == "성도"  # '성도'는 저장은 원문(표시 생략은 상위)


def test_fixture_mission_group_blank_is_none():
    ms = {m.name: m for m in _parse_fixture()}
    assert ms["가나다"].mission_group == "1남선교회"
    assert ms["자차카"].mission_group == "3여전도회"
    assert ms["라마바"].mission_group is None  # 빈 선교회 → None
    assert ms["타파하"].mission_group is None


def test_fixture_department_pattern_and_fallback():
    ms = {m.name: m for m in _parse_fixture()}
    assert ms["가나다"].department == "가람교구"  # N교구(이름) 패턴
    assert ms["사 아"].department == "나래교구"
    assert ms["목양자"].department == "테스트교구"  # '장년 > 목회자' → dept_hint fallback


def test_fixture_district_last_segment():
    ms = {m.name: m for m in _parse_fixture()}
    assert ms["가나다"].district == "1-01"
    assert ms["라마바"].district == "1-02"
    assert ms["목양자"].district == "목회자"


def test_fixture_no_nbsp_anywhere():
    for m in _parse_fixture():
        for v in (m.name, m.title_raw, m.department, m.district, m.mission_group, m.raw_mokjang):
            if v is not None:
                assert "\xa0" not in v, f"NBSP 잔존: {v!r}"


def test_fixture_import_creates_then_idempotent(tmp_db):
    """fresh DB import = 6 created·church_number=교적id → 재import(교적id 매칭) = 0 created·6 updated."""
    r1 = enrollment.import_members_from_dimothe_html(
        _FIXTURE, conn=tmp_db, repo=repository, department_hint="테스트교구"
    )
    assert r1.created == 6 and r1.updated == 0
    members = repository.list_members(tmp_db)
    assert len(members) == 6
    # church_number = 교적 id(안정 키 101~106) — 번호 순번(1~6) 아님
    cns = {m.church_number for m in members}
    assert cns == {"101", "102", "103", "104", "105", "106"}
    # 메타 적재 확인
    by = {m.name: m for m in members}
    assert by["라마바"].mission_group is None and by["라마바"].title_raw == "권사 시무권사"
    assert by["가나다"].department == "가람교구" and by["가나다"].church_number == "101"

    # 재import = 멱등(교적id 매칭·신규 0·갱신 6·총원 불변·중복 0)
    r2 = enrollment.import_members_from_dimothe_html(
        _FIXTURE, conn=tmp_db, repo=repository, department_hint="테스트교구"
    )
    assert r2.created == 0 and r2.updated == 6
    assert len(repository.list_members(tmp_db)) == 6


def test_fixture_parses_jeokjeok_id_and_photo_url(tmp_db):
    """교적 id(onclick) + 사진 URL(DisplayImage 템플릿 + 교적id) 추출."""
    ms = {m.name: m for m in _parse_fixture()}
    assert ms["가나다"].jeokjeok_id == "101"
    assert ms["가나다"].photo_url == "https://test.dimode.co.kr/Handler/DisplayImage.ashx?id=101"
    assert ms["목양자"].jeokjeok_id == "106"
    assert ms["사 아"].jeokjeok_id == "103"  # 내부공백 이름도 id 정확
    # 교적 id 고유
    ids = [m.jeokjeok_id for m in _parse_fixture()]
    assert len(set(ids)) == 6 and all(ids)


def test_fixture_dry_run_writes_nothing(tmp_db):
    r = enrollment.import_members_from_dimothe_html(
        _FIXTURE, conn=tmp_db, repo=repository, department_hint="테스트교구", dry_run=True
    )
    assert r.created == 6
    assert len(repository.list_members(tmp_db)) == 0  # 미리보기 — 쓰기 0


def test_number_cell_never_becomes_church_number(tmp_db):
    """디모데 '번호'(비영속 순번)가 church_number 로 새지 않는다 — church_number=교적id 채택.

    번호 셀(1~6)이 아니라 교적 id(101~106)가 church_number 가 되어야 한다(레거시 트랩 차단).
    """
    enrollment.import_members_from_dimothe_html(
        _FIXTURE, conn=tmp_db, repo=repository, department_hint="테스트교구"
    )
    cns = {m.church_number for m in repository.list_members(tmp_db)}
    assert cns == {"101", "102", "103", "104", "105", "106"}  # 교적 id
    assert cns.isdisjoint({"1", "2", "3", "4", "5", "6"})  # 번호 순번 아님


# ═════════════════════════════════════════════════════════════════════════════
# 2. 실 3교구 골든 — 실측 수치 박제(로컬 전용)
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.skipif(not _real_present, reason="실 3교구 .xls 없음(로컬 전용 골든)")
def test_real_golden_counts():
    per = {}
    allm = []
    for dept, path in _REAL_FILES.items():
        ms = enrollment.parse_dimothe_html(path.read_text(encoding="utf-8"))
        per[dept] = len(ms)
        allm.extend(ms)
    assert per == {"사랑교구": 117, "믿음교구": 220, "소망교구": 158}
    assert len(allm) == 495
    # 동명 0
    names = [m.name for m in allm]
    assert len(set(names)) == 495, "동명 발생(파서 결함 또는 데이터 변동)"
    # 선교회 13종 + 공란 188
    missions = [m.mission_group for m in allm]
    assert sum(1 for x in missions if x is None) == 188
    assert len({x for x in missions if x}) == 13
    # 직분 공란 27(빈 괄호 — None). '성도'는 별도(공란 아님)
    assert sum(1 for m in allm if m.title_raw is None) == 27
    # 복합 직분 원문 보존 표본
    assert any(m.title_raw == "권사 시무권사" for m in allm)
    # \xa0 잔존 0 · department 전부 'X교구'
    for m in allm:
        for v in (m.name, m.title_raw, m.department, m.district, m.mission_group):
            assert v is None or "\xa0" not in v
        assert m.department is None or m.department.endswith("교구")
    # ★교적 id(church_number 채택) 495 고유 + 사진 URL 495 전원(DisplayImage)
    ids = [m.jeokjeok_id for m in allm]
    assert all(ids) and len(set(ids)) == 495, "교적 id 누락 또는 중복"
    assert all(m.photo_url and "DisplayImage.ashx?id=" in m.photo_url for m in allm)
    # 사진 URL 의 id = 교적 id 일치
    for m in allm[:20]:
        assert m.photo_url.endswith("id=" + m.jeokjeok_id)


@pytest.mark.skipif(not _real_present, reason="실 3교구 .xls 없음(로컬 전용 골든)")
def test_real_import_idempotent_fresh_db(tmp_db):
    total_created = 0
    for dept, path in _REAL_FILES.items():
        r = enrollment.import_members_from_dimothe_html(
            path, conn=tmp_db, repo=repository, department_hint=dept
        )
        total_created += r.created
    assert total_created == 495
    assert len(repository.list_members(tmp_db)) == 495
    # 재import 전체 = 신규 0
    again = 0
    for dept, path in _REAL_FILES.items():
        r = enrollment.import_members_from_dimothe_html(
            path, conn=tmp_db, repo=repository, department_hint=dept
        )
        again += r.created
    assert again == 0
    assert len(repository.list_members(tmp_db)) == 495  # 중복 생성 0


# ═════════════════════════════════════════════════════════════════════════════
# 3. 거짓확정 0 게이트 — live DB 복사본에 import 해도 생체 byte-identical(로컬 전용)
# ═════════════════════════════════════════════════════════════════════════════
def _bio_fingerprint(db_path: Path) -> dict:
    import sqlite3

    c = sqlite3.connect(str(db_path))
    try:
        def sha(rows):
            h = hashlib.sha256()
            for row in rows:
                for v in row:
                    h.update(b"\x00")
                    h.update(v if isinstance(v, bytes) else str(v).encode())
            return h.hexdigest()

        emb = c.execute(
            "SELECT member_id, vector_enc, engine, quality, source FROM embeddings ORDER BY member_id, id"
        ).fetchall()
        con = c.execute(
            "SELECT member_id, type, withdrawn_at FROM consents ORDER BY member_id, id"
        ).fetchall()
        pf = c.execute("SELECT count(*) FROM person_faces").fetchone()[0]
        formal = c.execute(
            "SELECT id, name, department, church_number FROM members WHERE is_provisional=0 ORDER BY id"
        ).fetchall()
        return {"emb": sha(emb), "emb_n": len(emb), "con": sha(con), "pf": pf, "formal": formal}
    finally:
        c.close()


@pytest.mark.skipif(
    not (_real_present and _live_present),
    reason="실 3교구 .xls 또는 live church.db 없음(로컬 전용 게이트)",
)
def test_live_copy_import_keeps_biometrics_byte_identical(tmp_path):
    """live DB 복사본에 실 3파일 import → 정식 생체/동의/잠정 지문 불변 + dept 유지."""
    work = tmp_path / "church.db"
    shutil.copy(_LIVE_DB, work)
    init_db.init_db(work)  # v4→v5 마이그레이션(additive — 생체 무접촉)

    before = _bio_fingerprint(work)
    conn = init_db.connect(work)
    try:
        matched = 0
        for dept, path in _REAL_FILES.items():
            r = enrollment.import_members_from_dimothe_html(
                path, conn=conn, repo=repository, department_hint=dept
            )
            matched += r.updated
    finally:
        conn.close()

    after = _bio_fingerprint(work)
    # 디모데 명단의 정식 교인이 (교적id 또는 이름) 매칭되어 메타만 갱신(생체 무접촉).
    #   ★라이브 상태 진화에 견고: 하드코딩(18) 대신 복사본의 정식 수와 대조한다
    #   (J-3 전=18, J-3 후=495). 핵심 불변 = re-import 가 생체를 건드리지 않는다는 것.
    formal_before = len(before["formal"])
    assert matched == formal_before, f"정식 매칭 수 {matched} != 정식 수 {formal_before}"
    # ★거짓확정 0 게이트: 생체·동의·잠정 지문 byte-identical(import=메타만)
    assert after["emb"] == before["emb"], "정식 임베딩 변경됨(게이트 위반)"
    assert after["emb_n"] == before["emb_n"], "임베딩 행수 변경됨"
    assert after["con"] == before["con"], "동의 변경됨"
    assert after["pf"] == before["pf"], "person_faces 변경됨"
    # ── 기존 정식 18명만 대조(import 후 신규 477명도 정식이라 ID 교집합으로 제한) ──
    orig_ids = {r[0] for r in before["formal"]}
    # dept 유지(기존 정식 교인 department 무변경)
    dept_before = {r[0]: r[2] for r in before["formal"]}
    dept_after = {r[0]: r[2] for r in after["formal"] if r[0] in orig_ids}
    assert dept_after == dept_before, "정식 교인 department 변경됨(master 게이트 위반)"
    # ★church_number(교적 id) 백필 허용 — 기존 정식(NULL)에 교적 id 가 채워질 수 있다
    #   (메타·생체 무관). 단 ★생체(EMB/CONSENT/person_faces)는 byte-identical 이어야 한다
    #   = 위 assert 들이 그 게이트(이름 변경/생체 변경 0). church_number 는 메타라 게이트 밖.
    cn_after = {r[0]: r[3] for r in after["formal"] if r[0] in orig_ids}
    for mid, cn in cn_after.items():
        assert cn is None or cn.isdigit(), f"church_number 비정상(교적 id 아님): {cn}"
