"""j3_live_enroll.py — J-3 본진(라이브 enroll·박사 명시 승인). 백업·게이트·자동롤백 내장.

★라이브 church.db 에 직접 작업한다(스모크와 달리 본진). 반드시 **서비스 중지 상태**에서
실행한다(WAL 경합 방지 — 호출자가 tunnel_stop 선행). 절차:
  ⑴ 백업 data/church.db.bak-20260615-preJ3-live (+ integrity_check)
  ⑵ import_members_from_dimothe_html 명단 495(church_number=교적id·멱등·기존18 백필)
     + 신규 정식 D-22 교적동의(grant_jeokjeok_consent·기존18 동의 무접촉)
  ⑶ enroll_faces_from_folder jeokjeok 495 → 임베딩(ADD-only)
  ⑷ ★게이트: 정식18 기존 임베딩 행 byte-identical(master baseline EMB fbd5288f)·
     consents(18) 불변(981f4873)·person_faces 불변(579)·integrity ok. **위반=즉시 자동 롤백**.
  ⑸ 22(±) 미검출 분류(placeholder vs 검출실패) 리포트.
★불변: 외부전송 0·평문 비영속·자동 promote 0. 게이트 위반 시 백업 복원(가역).
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402
from app.db import init_db, repository as repo  # noqa: E402
from app.security.crypto import Crypto, KeyManager  # noqa: E402
from app.security.audit import Audit  # noqa: E402
from app.engine.face_engine import OpenCVEngine  # noqa: E402
from app.services import enrollment  # noqa: E402

_LIVE = _ROOT / "data" / "church.db"
_BACKUP = _ROOT / "data" / "church.db.bak-20260615-preJ3-live"
_INTAKE = _ROOT / "data" / "photos_intake"
_DEPTS = {
    "사랑교구": _INTAKE / "사랑교구" / "사랑교구목록_260615.xls",
    "믿음교구": _INTAKE / "믿음교구" / "믿음교구목록_260615.xls",
    "소망교구": _INTAKE / "소망교구" / "소망교구목록_260615.xls",
}
_GRANTED_AT = "2026-06-15T00:00:00"
# master baseline(정식18 생체·/tmp/frar_gate.py 기준 — member_id,vector_enc,engine,quality,source).
_BASELINE_EMB = "fbd5288f71b98ce02955103af961a6bb67a7be47813b49f366dceda1c7a3e8b0"
_BASELINE_CON = "981f4873a2e2cb8f0b4affb64847f1285c07226e22ad6b81f6a35bc9c794aa3b"
_BASELINE_PF = 579


def _sha(rows) -> str:
    h = hashlib.sha256()
    for row in rows:
        for v in row:
            h.update(b"\x00")
            h.update(v if isinstance(v, bytes) else str(v).encode())
    return h.hexdigest()


def _emb_rows_for_members(conn, member_ids) -> list:
    """주어진 member 들의 임베딩 행(master 기준 컬럼·id 포함)."""
    ids = ",".join(str(i) for i in sorted(member_ids)) or "0"
    return conn.execute(
        f"SELECT id, member_id, vector_enc, engine, quality, source FROM embeddings "
        f"WHERE member_id IN ({ids}) ORDER BY member_id, id"
    ).fetchall()


def _rollback(reason: str) -> int:
    print(f"\n★게이트 위반/오류 — 롤백: {reason}")
    for ext in ("", "-wal", "-shm"):
        p = Path(str(_LIVE) + ext)
        if p.exists():
            p.unlink()
    shutil.copy(_BACKUP, _LIVE)
    print(f"롤백 완료: {_BACKUP} → {_LIVE} (wal/shm 제거). 재기동 전 상태 복원.")
    return 3


def main() -> int:
    if not _LIVE.exists():
        print("⚠️ 라이브 church.db 없음 — 중단.")
        return 1

    # ⑴ 백업 + integrity
    shutil.copy(_LIVE, _BACKUP)
    import sqlite3
    ig = sqlite3.connect(str(_BACKUP)).execute("PRAGMA integrity_check").fetchone()[0]
    print(f"⑴ 백업: {_BACKUP} (integrity={ig}). 롤백 1줄=cp '{_BACKUP}' '{_LIVE}' && rm -f '{_LIVE}'-wal '{_LIVE}'-shm")
    if ig != "ok":
        return _rollback("백업 integrity 비정상")

    init_db.init_db(_LIVE)  # v6 — additive·no-op
    conn = init_db.connect(_LIVE)
    km = KeyManager(); km.load_active()
    crypto = Crypto(km); audit = Audit(km)
    engine = OpenCVEngine()

    # BEFORE 스냅샷(정식 18 기존 생체)
    orig_ids = {int(r[0]) for r in conn.execute("SELECT id FROM members WHERE is_provisional=0")}
    before_emb = _emb_rows_for_members(conn, orig_ids)
    before_emb_ids = {r[0] for r in before_emb}
    before_emb_sha = _sha([r[1:] for r in before_emb])  # master 기준 컬럼(id 제외)
    before_con = conn.execute(
        "SELECT member_id, type, withdrawn_at FROM consents WHERE member_id IN (%s) ORDER BY member_id, id"
        % (",".join(str(i) for i in sorted(orig_ids)) or "0")).fetchall()
    before_con_sha = _sha(before_con)
    before_pf = conn.execute("SELECT COUNT(*) FROM person_faces").fetchone()[0]
    before_emb_n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    print(f"BEFORE: 정식 {len(orig_ids)}·임베딩 {before_emb_n}행(정식기존 {len(before_emb)})·pf {before_pf}")
    print(f"  baseline 정합: EMB {before_emb_sha[:16]}(기대 {_BASELINE_EMB[:16]}·{'OK' if before_emb_sha==_BASELINE_EMB else '불일치'}) "
          f"CON {'OK' if before_con_sha==_BASELINE_CON else '불일치'} pf {'OK' if before_pf==_BASELINE_PF else '불일치'}")

    try:
        # ⑵ import 495
        imp = {"created": 0, "updated": 0, "skipped": 0}
        for dept, path in _DEPTS.items():
            r = enrollment.import_members_from_dimothe_html(path, conn=conn, repo=repo, department_hint=dept)
            imp["created"] += r.created; imp["updated"] += r.updated
            imp["skipped"] += len(getattr(r, "skipped", []) or [])
        formal_after = conn.execute("SELECT id, church_number FROM members WHERE is_provisional=0").fetchall()
        cn_distinct = len({r[1] for r in formal_after if r[1] is not None})
        backfilled = sum(1 for r in formal_after if int(r[0]) in orig_ids and r[1] and str(r[1]).isdigit())
        print(f"⑵ import: created {imp['created']}·updated {imp['updated']}·skipped {imp['skipped']} "
              f"· 정식총 {len(formal_after)} · church_number distinct {cn_distinct} · 기존18 백필 {backfilled}/{len(orig_ids)}")

        # 신규 정식 D-22 동의(기존 18 무접촉)
        new_ids = [int(r[0]) for r in formal_after if int(r[0]) not in orig_ids]
        for mid in new_ids:
            enrollment.grant_jeokjeok_consent(mid, conn=conn, repo=repo, granted_at=_GRANTED_AT)
        print(f"    D-22 동의(신규 정식) {len(new_ids)}명 (기존18 동의 무접촉)")

        # ⑶ enroll jeokjeok 495
        def fn_to_cn(filename: str):
            stem = Path(filename).stem
            return stem.split("_", 1)[0] if stem else None
        enr = {"enrolled": 0, "failed": 0}; fail_reasons = {}; fail_samples = []
        for dept in _DEPTS:
            folder = _INTAKE / dept / "jeokjeok"
            if not folder.is_dir():
                continue
            rep = enrollment.enroll_faces_from_folder(
                folder, conn=conn, repo=repo, engine=engine, crypto=crypto,
                audit=audit, config=config, filename_to_church_number=fn_to_cn)
            enr["enrolled"] += len(rep.enrolled); enr["failed"] += len(rep.failed)
            for fn, reason in rep.failed:
                key = "미검출" if ("찾지 못" in reason or ("얼굴" in reason and "없" in reason)) else (
                    "저해상" if ("px" in reason or "작" in reason) else (
                        "동의없음" if "동의" in reason else "기타"))
                fail_reasons[key] = fail_reasons.get(key, 0) + 1
                if len(fail_samples) < 25:
                    fail_samples.append((fn, reason[:70]))
        after_emb_n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
        print(f"⑶ enroll: enrolled {enr['enrolled']}·failed {enr['failed']} (사유 {fail_reasons}) "
              f"· 임베딩 {before_emb_n}→{after_emb_n}(+{after_emb_n-before_emb_n})")
    except Exception as e:  # noqa: BLE001
        conn.close()
        return _rollback(f"import/enroll 예외: {e}")

    # ⑷ ★게이트
    after_emb = _emb_rows_for_members(conn, orig_ids)
    after_orig_subset = [r[1:] for r in after_emb if r[0] in before_emb_ids]
    after_orig_sha = _sha(after_orig_subset)
    after_con = conn.execute(
        "SELECT member_id, type, withdrawn_at FROM consents WHERE member_id IN (%s) ORDER BY member_id, id"
        % (",".join(str(i) for i in sorted(orig_ids)) or "0")).fetchall()
    after_con_sha = _sha(after_con)
    after_pf = conn.execute("SELECT COUNT(*) FROM person_faces").fetchone()[0]
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    emb_gate = (after_orig_sha == before_emb_sha == _BASELINE_EMB) and (len(after_orig_subset) == len(before_emb))
    con_gate = (after_con_sha == before_con_sha == _BASELINE_CON)
    pf_gate = (after_pf == before_pf == _BASELINE_PF)
    ig_gate = (integrity == "ok")
    print("⑷ ★게이트(정식18 기존생체 byte-identical·ADD-only):")
    print(f"    EMB(기존 {len(before_emb)}행) byte-identical baseline: {'PASS' if emb_gate else 'FAIL'} ({after_orig_sha[:16]})")
    print(f"    CONSENT(18) 불변: {'PASS' if con_gate else 'FAIL'} · person_faces 불변: {'PASS' if pf_gate else 'FAIL'}({after_pf}) · integrity: {integrity}")
    gate = emb_gate and con_gate and pf_gate and ig_gate
    members_n = conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    formal_n = conn.execute("SELECT COUNT(*) FROM members WHERE is_provisional=0").fetchone()[0]
    conn.close()

    if not gate:
        return _rollback("정식18 생체 게이트 위반")

    print(f"\n⑸ 미검출 {enr['failed']}건 분류: {fail_reasons}")
    for fn, reason in fail_samples[:25]:
        print(f"     - {fn}: {reason}")
    print(f"\n★게이트 PASS. members {members_n}(formal {formal_n})·embeddings {after_emb_n}·pf {after_pf}·integrity {integrity}.")
    print(f"백업={_BACKUP}. enrolled {enr['enrolled']}·failed {enr['failed']}(이름만 등록).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
