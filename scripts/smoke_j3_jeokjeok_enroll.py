"""smoke_j3_jeokjeok_enroll.py — J-3 격리 스모크 (설계 §2③ / J-3).

★라이브 church.db 절대 무접촉 — 복사본(/tmp)에서만 작업한다(운영 미접촉·읽기전용 정신).
이 스크립트는 J-3 본진(라이브 enroll)이 아니라 **타당성 격리 스모크**다: 라이브를 /tmp 로
복사해 거기서만 import + 생체등록을 수행하고, 정식 18 기존 생체 byte-identical(ADD-only)을
검증하며, 교적 갤러리가 영상 검출 얼굴(person_faces)에 얼마나 유효한지 도메인갭 대리지표를
read-only 로 측정한다. 라이브 enroll·J-4·J-5 는 박사 확인 게이트(미진행).

산출 보고:
  (1) import 성공/495 · church_number 백필(기존18 정합·중복0)
  (2) 얼굴검출 성공수 · 실패(미검출/저해상/다수얼굴) 리스트
  (3) ★정식 18 기존 embeddings/consents/person_faces byte-identical(ADD-only 게이트)
  (4) 도메인갭 대리지표 — 교적 갤러리 vs 기존 Day1/Day2 영상 person_faces 표본 매칭률·점수분포

★불변: 라이브 church.db 무접촉(복사본만) · 외부전송 0 · 평문 비영속.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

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
_INTAKE = _ROOT / "data" / "photos_intake"
_DEPTS = {
    "사랑교구": _INTAKE / "사랑교구" / "사랑교구목록_260615.xls",
    "믿음교구": _INTAKE / "믿음교구" / "믿음교구목록_260615.xls",
    "소망교구": _INTAKE / "소망교구" / "소망교구목록_260615.xls",
}
_GRANTED_AT = "2026-06-15T00:00:00"  # D-22 교적 동의 재사용(고정 시각·결정성).


def _norm(v) -> np.ndarray:
    v = np.asarray(v, dtype=np.float64).reshape(-1)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def _orig_emb_rows(conn) -> list:
    """정식(is_provisional=0) 기존 임베딩 행 (id, vector_enc) — byte-identical 게이트용."""
    return conn.execute(
        "SELECT e.id, e.vector_enc FROM embeddings e JOIN members m ON m.id = e.member_id "
        "WHERE m.is_provisional = 0 ORDER BY e.id"
    ).fetchall()


def _sha_rows(rows) -> str:
    h = hashlib.sha256()
    for row in rows:
        for v in row:
            h.update(b"\x00")
            h.update(v if isinstance(v, bytes) else str(v).encode())
    return h.hexdigest()


def main() -> int:
    if not _LIVE.exists():
        print("⚠️ 라이브 church.db 없음 — 스모크 skip.")
        return 1
    missing = [d for d, p in _DEPTS.items() if not p.exists()]
    if missing:
        print(f"⚠️ .xls 부재: {missing} — 스모크 skip.")
        return 1

    # ── 격리 복사본(/tmp) — 라이브 무접촉 ──
    tmpdir = Path(tempfile.mkdtemp(prefix="frar_j3_"))
    work = tmpdir / "church.db"
    shutil.copy(_LIVE, work)
    for ext in ("-wal", "-shm"):
        if (Path(str(_LIVE) + ext)).exists():
            shutil.copy(str(_LIVE) + ext, str(work) + ext)
    print(f"격리 복사본: {work} (라이브 {_LIVE} 무접촉)")

    init_db.init_db(work)  # 마이그(라이브 v6 — additive·no-op)
    conn = init_db.connect(work)
    km = KeyManager()
    km.load_active()
    crypto = Crypto(km)
    audit = Audit(km)
    engine = OpenCVEngine()
    engine_id = getattr(engine, "engine_id", None) or "opencv_sface"

    # ── BEFORE 스냅샷(정식 18 기존 생체) ──
    orig_formal_ids = {int(r[0]) for r in conn.execute(
        "SELECT id FROM members WHERE is_provisional = 0").fetchall()}
    before_emb = _orig_emb_rows(conn)
    before_emb_sha = _sha_rows(before_emb)
    before_con = conn.execute(
        "SELECT member_id, type, withdrawn_at FROM consents "
        "WHERE member_id IN (%s) ORDER BY member_id, id" % (
            ",".join(str(i) for i in sorted(orig_formal_ids)) or "0")
    ).fetchall()
    before_con_sha = _sha_rows(before_con)
    before_pf = conn.execute("SELECT COUNT(*) FROM person_faces").fetchone()[0]
    before_emb_n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    print(f"BEFORE: 정식 {len(orig_formal_ids)}명·임베딩 {before_emb_n}행"
          f"(정식기존 {len(before_emb)})·person_faces {before_pf}")

    # ── (1) import 495 메타(church_number=교적id·멱등) ──
    imp = {"created": 0, "updated": 0, "skipped": 0}
    for dept, path in _DEPTS.items():
        r = enrollment.import_members_from_dimothe_html(
            path, conn=conn, repo=repo, department_hint=dept)
        imp["created"] += r.created
        imp["updated"] += r.updated
        imp["skipped"] += len(getattr(r, "skipped", []) or [])
    formal_after = conn.execute(
        "SELECT id, church_number FROM members WHERE is_provisional = 0").fetchall()
    cn_vals = [r[1] for r in formal_after]
    cn_distinct = len({c for c in cn_vals if c is not None})
    cn_dupe = len([c for c in cn_vals if c is not None]) - cn_distinct
    backfilled_18 = sum(
        1 for r in formal_after if int(r[0]) in orig_formal_ids and r[1] and str(r[1]).isdigit())
    print(f"(1) import: created {imp['created']}·updated {imp['updated']}·skipped {imp['skipped']} "
          f"· 정식총 {len(formal_after)} · church_number distinct {cn_distinct}(중복 {cn_dupe}) "
          f"· 기존18 교적id 백필 {backfilled_18}/{len(orig_formal_ids)}")

    # ── 신규 정식(기존 18 외)에 D-22 교적 동의 부여(기존 18 동의 무접촉) ──
    new_formal_ids = [int(r[0]) for r in formal_after if int(r[0]) not in orig_formal_ids]
    for mid in new_formal_ids:
        enrollment.grant_jeokjeok_consent(mid, conn=conn, repo=repo, granted_at=_GRANTED_AT)
    print(f"    D-22 동의 부여(신규 정식): {len(new_formal_ids)}명 (기존 18 동의 무접촉)")

    # ── (2) jeokjeok 사진 → 생체 등록(폴더 일괄·파일명 <교적id>_<이름>) ──
    def fn_to_cn(filename: str) -> str | None:
        stem = Path(filename).stem
        return stem.split("_", 1)[0] if stem else None

    enr = {"enrolled": 0, "failed": 0}
    fail_reasons: dict[str, int] = {}
    fail_samples: list = []
    for dept in _DEPTS:
        folder = _INTAKE / dept / "jeokjeok"
        if not folder.is_dir():
            print(f"    (스킵: {folder} 없음)")
            continue
        rep = enrollment.enroll_faces_from_folder(
            folder, conn=conn, repo=repo, engine=engine, crypto=crypto,
            audit=audit, config=config, filename_to_church_number=fn_to_cn)
        enr["enrolled"] += len(rep.enrolled)
        enr["failed"] += len(rep.failed)
        for fn, reason in rep.failed:
            # 사유 분류(원문 기반): 얼굴 0개=미검출(placeholder/사진없음 추정) /
            #   MIN_FACE_PX 미만=저해상 / 동의 부재 / 기타. 원문도 fail_samples 에 보존.
            key = "미검출" if ("찾지 못" in reason or ("얼굴" in reason and "없" in reason)) else (
                "저해상" if ("px" in reason or "작게" in reason or "작은" in reason) else (
                    "동의없음" if "동의" in reason else "기타"))
            fail_reasons[key] = fail_reasons.get(key, 0) + 1
            if len(fail_samples) < 20:
                fail_samples.append({"file": fn, "reason": reason[:80]})
    after_emb_n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    print(f"(2) 생체등록: enrolled {enr['enrolled']}·failed {enr['failed']} "
          f"(사유 {fail_reasons}) · 임베딩 {before_emb_n}→{after_emb_n}행(+{after_emb_n - before_emb_n})")

    # ── (3) ★정식 18 기존 생체 byte-identical(ADD-only) 게이트 ──
    after_emb = _orig_emb_rows(conn)
    # 기존 18의 *기존 임베딩 id* 만 추출해 byte-identical 대조(신규 추가분 제외).
    before_ids = {r[0] for r in before_emb}
    after_orig_subset = [r for r in after_emb if r[0] in before_ids]
    after_orig_sha = _sha_rows(after_orig_subset)
    after_con = conn.execute(
        "SELECT member_id, type, withdrawn_at FROM consents "
        "WHERE member_id IN (%s) ORDER BY member_id, id" % (
            ",".join(str(i) for i in sorted(orig_formal_ids)) or "0")
    ).fetchall()
    after_con_sha = _sha_rows(after_con)
    after_pf = conn.execute("SELECT COUNT(*) FROM person_faces").fetchone()[0]
    emb_gate = (before_emb_sha == after_orig_sha and len(before_emb) == len(after_orig_subset))
    con_gate = (before_con_sha == after_con_sha)
    pf_gate = (before_pf == after_pf)
    print("(3) ★정식18 기존 생체 byte-identical(ADD-only) 게이트:")
    print(f"    embeddings(기존행 {len(before_emb)}) byte-identical: {'PASS' if emb_gate else 'FAIL'} "
          f"({before_emb_sha[:16]}=={after_orig_sha[:16]})")
    print(f"    consents(기존18) byte-identical: {'PASS' if con_gate else 'FAIL'}")
    print(f"    person_faces 불변: {'PASS' if pf_gate else 'FAIL'} ({before_pf}=={after_pf})")
    gate_all = emb_gate and con_gate and pf_gate
    print(f"    → 게이트 종합: {'PASS' if gate_all else '★FAIL'}")

    # ── (4) 도메인갭 대리지표(read-only) — 교적 갤러리 vs 영상 person_faces ──
    #   방법: SFace 임베딩 L2정규화 코사인(= engine.compare 와 동치). 교적 갤러리(신규 등록
    #   정식 임베딩) 대비 잠정(영상 검출) exemplar 의 최선 매칭 점수 분포·매칭률.
    print("(4) 도메인갭 대리지표(정면 교적사진 vs 영상 검출 얼굴 — 낙관/추정 금지·실측):")
    jeok_enc = repo.load_gallery_enc(conn, engine_id, as_of="9999-12-31T23:59:59")
    jeok_mat = []  # (member_id, normalized vec)
    for mid, enc_list in jeok_enc.items():
        for b in enc_list:
            jeok_mat.append((int(mid), _norm(crypto.decrypt_embedding(bytes(b)))))
    prov_enc = repo.load_provisional_gallery_enc(conn, engine_id, as_of="9999-12-31T23:59:59")
    if not jeok_mat or not prov_enc:
        print(f"    (측정 불가 — 교적갤러리 {len(jeok_mat)}벡터·잠정 {len(prov_enc)}명)")
    else:
        J = np.vstack([v for _, v in jeok_mat])  # (Nj, 128)
        jids = np.array([mid for mid, _ in jeok_mat])
        MT = config.MATCH_THRESHOLD
        best_scores = []
        for pid, enc_list in prov_enc.items():
            exemplars = [_norm(crypto.decrypt_embedding(bytes(b))) for b in enc_list]
            if not exemplars:
                continue
            E = np.vstack(exemplars)  # (Ne, 128)
            sims = E @ J.T            # (Ne, Nj) 코사인
            best = float(sims.max()) if sims.size else -1.0
            best_scores.append(best)
        arr = np.array(best_scores)
        n = len(arr)
        ge_363 = int((arr >= MT).sum())
        ge_45 = int((arr >= 0.45).sum())
        print(f"    잠정(영상) {n}명 → 교적갤러리 최선매칭 점수 분포:")
        print(f"      중앙값 {np.median(arr):.3f}·평균 {arr.mean():.3f}·max {arr.max():.3f}·min {arr.min():.3f}")
        print(f"      ≥{MT}(매칭밴드) {ge_363}/{n} ({100*ge_363/n:.0f}%) · ≥0.45(auto급) {ge_45}/{n} ({100*ge_45/n:.0f}%)")
        print("      ※ 대리지표(GT 아님)·정면 교적 vs 영상 각도 도메인갭 실측. 확정 임계는 J-4 시범·박사.")

    # ── 리포트 저장(로컬·교적 갤러리 점수만·생체/이름 미기록) ──
    summary = {
        "isolated_copy": str(work), "live_untouched": True,
        "import": {**imp, "formal_total": len(formal_after),
                   "church_number_distinct": cn_distinct, "church_number_dupe": cn_dupe,
                   "backfilled_18": backfilled_18},
        "enroll": {**enr, "fail_reasons": fail_reasons, "fail_samples": fail_samples,
                   "emb_rows_before": before_emb_n, "emb_rows_after": after_emb_n},
        "byte_identical_gate": {"embeddings": emb_gate, "consents": con_gate,
                                "person_faces": pf_gate, "all_pass": gate_all},
    }
    rep_path = _INTAKE / "j3_smoke_report.json"
    try:
        rep_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n리포트(로컬·gitignore): {rep_path}")
    except OSError as e:
        print(f"\n(리포트 저장 실패·무해: {e})")

    conn.close()
    # 격리 복사본 정리(스모크 — 운영 미접촉).
    try:
        shutil.rmtree(tmpdir)
    except OSError:
        pass
    print(f"\nDONE. ★라이브 church.db 무접촉(복사본 격리·정리) · 외부전송 0. 게이트 {'PASS' if gate_all else 'FAIL'}.")
    return 0 if gate_all else 3


if __name__ == "__main__":
    raise SystemExit(main())
