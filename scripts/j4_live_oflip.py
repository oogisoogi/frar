"""j4_live_oflip.py — J-4 라이브 O-flip(박사 명시 승인·T=0.50·마진0.05). 백업·게이트·자동롤백.

★라이브 church.db 직접 작업(서비스 중지 상태에서 실행 — promote 가 wal_checkpoint 요구).
잠정 인물 → 교적 명단 자동 귀속 + 출석 O 반영:
  · 확실분(교적 갤러리 최선매칭 best≥0.50 AND 마진≥0.05)만 promote_person_returning
    (잠정→교적 X·ADD-only 임베딩·출석 재배선) + 재배선 출석 status→'auto'(O).
    (잠정의 pending 출석은 '검출됐으나 미식별' — 식별되면 auto 검출=O 로 정직.)
  · 애매분(< 0.50 or 마진부족)=손대지 않음(pending=검수필요 큐 유지·교역자 1클릭).
★거짓확정0: 보수 T=0.50·추측 O 금지·자동귀속 확실분만·애매 자동확정 절대 금지.
★게이트(위반=즉시 자동 롤백): 정식18 원본 임베딩 byte-identical(baseline·ADD-only)·
  consents(18) 불변·integrity ok. 외부전송0.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import sys
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402
from app.db import init_db, repository as repo  # noqa: E402
from app.security.crypto import Crypto, KeyManager  # noqa: E402
from app.security.audit import Audit  # noqa: E402
from app.services import persons  # noqa: E402

_LIVE = _ROOT / "data" / "church.db"
_BACKUP = _ROOT / "data" / "church.db.bak-20260615-preJ4-oflip"
_FAR = "9999-12-31T23:59:59"
_DAY = {"2026-06-07": "Day1", "2026-06-14": "Day2"}
_T = 0.50           # 박사 확정 임계
_MARGIN = 0.05      # 마진게이트
# 원본 18 정식(J-3 전) member id — baseline 게이트 대상.
_ORIG18 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 98, 99, 100, 101, 102, 103]
_BASELINE_EMB = "fbd5288f71b98ce02955103af961a6bb67a7be47813b49f366dceda1c7a3e8b0"


def _norm(v):
    v = np.asarray(v, dtype=np.float64).reshape(-1)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def _orig18_emb_sha(conn) -> tuple:
    """원본 18 정식의 *원본* 임베딩(member별 최저 id 1개=J-3 전 원본) byte-identical SHA.

    J-3 이후 각 원본 member 는 임베딩 2개(원본1 + 교적신규1)다 — 원본은 member 별 최저 id.
    """
    seen = {}; picked = []
    for r in conn.execute(
        "SELECT id, member_id, vector_enc, engine, quality, source FROM embeddings "
        "WHERE member_id IN (%s) ORDER BY member_id, id" % ",".join(map(str, _ORIG18))):
        if r[1] not in seen:
            seen[r[1]] = True; picked.append(r)
    h = hashlib.sha256()
    for r in picked:
        for v in r[1:]:
            h.update(b"\x00"); h.update(v if isinstance(v, bytes) else str(v).encode())
    return h.hexdigest(), len(picked)


def _con18_sha(conn) -> str:
    rows = conn.execute(
        "SELECT member_id, type, withdrawn_at FROM consents WHERE member_id IN (%s) ORDER BY member_id, id"
        % ",".join(map(str, _ORIG18))).fetchall()
    h = hashlib.sha256()
    for r in rows:
        for v in r:
            h.update(b"\x00"); h.update(v if isinstance(v, bytes) else str(v).encode())
    return h.hexdigest()


def _att_O_by_day(conn) -> dict:
    d = {"Day1": set(), "Day2": set()}
    for mid, date in conn.execute(
        "SELECT a.member_id, s.date FROM attendance a JOIN services s ON a.service_id=s.id "
        "WHERE a.status IN ('auto','manual_confirmed') AND a.member_id IS NOT NULL"):
        if _DAY.get(date) in d:
            d[_DAY[date]].add(int(mid))
    return d


def _rollback(reason: str) -> int:
    print(f"\n★게이트 위반/오류 — 롤백: {reason}")
    for ext in ("", "-wal", "-shm"):
        p = Path(str(_LIVE) + ext)
        if p.exists():
            p.unlink()
    shutil.copy(_BACKUP, _LIVE)
    print(f"롤백 완료: {_BACKUP} → {_LIVE}")
    return 3


def main() -> int:
    if not _LIVE.exists():
        print("라이브 church.db 없음 — 중단."); return 1
    shutil.copy(_LIVE, _BACKUP)
    ig = sqlite3.connect(str(_BACKUP)).execute("PRAGMA integrity_check").fetchone()[0]
    print(f"⑴ 백업: {_BACKUP} (integrity={ig}). 롤백=cp '{_BACKUP}' '{_LIVE}' && rm -f '{_LIVE}'-wal '{_LIVE}'-shm")
    if ig != "ok":
        return _rollback("백업 integrity 비정상")

    init_db.init_db(_LIVE)
    conn = init_db.connect(_LIVE)
    km = KeyManager(); km.load_active()
    crypto = Crypto(km); audit = Audit(km)
    engine_id = "opencv_sface"

    before_emb_sha, n_orig = _orig18_emb_sha(conn)
    before_con_sha = _con18_sha(conn)
    before_O = _att_O_by_day(conn)
    print(f"BEFORE: 원본18 임베딩 {n_orig}행 SHA {before_emb_sha[:16]}(baseline {'OK' if before_emb_sha==_BASELINE_EMB else '불일치'}) · "
          f"확정O Day1 {len(before_O['Day1'])}·Day2 {len(before_O['Day2'])}")

    # ── 잠정 × 교적 갤러리 최선매칭(member-max)·마진 ──
    gal_enc = repo.load_gallery_enc(conn, engine_id, as_of=_FAR)
    G = [];
    for mid, lst in gal_enc.items():
        for b in lst:
            G.append((int(mid), _norm(crypto.decrypt_embedding(bytes(b)))))
    Gmat = np.vstack([v for _, v in G]); Gids = np.array([mid for mid, _ in G])
    prov_enc = repo.load_provisional_gallery_enc(conn, engine_id, as_of=_FAR)

    certain = []  # (pid, X, best, margin)
    review = 0
    for pid, lst in prov_enc.items():
        exem = [_norm(crypto.decrypt_embedding(bytes(b))) for b in lst]
        if not exem:
            continue
        sims = np.vstack(exem) @ Gmat.T
        per = sims.max(axis=0)
        seen = {}
        for j in np.argsort(-per):
            mid = int(Gids[j])
            if mid not in seen:
                seen[mid] = float(per[j])
        ranked = sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
        best_mid, best = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else None
        margin = (best - second) if second is not None else 1.0
        if best >= _T and margin >= _MARGIN:
            certain.append((int(pid), best_mid, best, margin))
        else:
            review += 1
    print(f"⑵ 분류: 확실(자동귀속) {len(certain)}명 · 검수필요 {review}명 (T={_T}·margin≥{_MARGIN})")

    # ── 확실분 promote(잠정→교적 X·ADD-only) + 재배선 출석 status→auto(O) ──
    try:
        promoted = 0; faces_total = 0; oflip_rows = 0
        for pid, X, best, margin in certain:
            # promote 전 잠정의 pending 출석 service 기록
            svc_ids = [int(r[0]) for r in conn.execute(
                "SELECT service_id FROM attendance WHERE member_id=? AND status='pending'", (pid,))]
            res = persons.promote_person_returning(
                pid, X, conn=conn, repo=repo, crypto=crypto, audit=audit, by="J4-oflip-T0.50")
            promoted += 1; faces_total += res.get("faces_copied", 0)
            # 재배선된 X 출석(그 service들)을 auto(O)로 — '검출됐으나 미식별'→식별 완료.
            if svc_ids:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "UPDATE attendance SET status='auto' WHERE member_id=? AND status='pending' "
                    "AND service_id IN (%s)" % ",".join("?" * len(svc_ids)),
                    [X] + svc_ids)
                oflip_rows += cur.rowcount
                conn.execute("COMMIT")
        print(f"    promote {promoted}명·exemplar 이관 {faces_total}·출석 O-flip {oflip_rows}행")
    except Exception as e:  # noqa: BLE001
        conn.close()
        return _rollback(f"promote/oflip 예외: {e}")

    # ── ⑷ 게이트 ──
    after_emb_sha, n_after = _orig18_emb_sha(conn)
    after_con_sha = _con18_sha(conn)
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    emb_gate = (after_emb_sha == before_emb_sha == _BASELINE_EMB and n_after == n_orig)
    con_gate = (after_con_sha == before_con_sha)
    ig_gate = (integrity == "ok")
    after_O = _att_O_by_day(conn)
    prov_left = conn.execute("SELECT COUNT(*) FROM members WHERE is_provisional=1").fetchone()[0]
    members_n = conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    emb_n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    att_dist = dict(conn.execute("SELECT status, COUNT(*) FROM attendance GROUP BY status").fetchall())
    conn.close()

    print(f"⑷ ★게이트: 원본18 임베딩 byte-identical {'PASS' if emb_gate else 'FAIL'}({after_emb_sha[:16]}) · "
          f"consents(18) 불변 {'PASS' if con_gate else 'FAIL'} · integrity {integrity}")
    if not (emb_gate and con_gate and ig_gate):
        return _rollback("정식18 생체 게이트 위반")

    print(f"\n⑹ before/after(확정 O distinct·Day): Day1 {len(before_O['Day1'])}→{len(after_O['Day1'])}"
          f"(+{len(after_O['Day1'])-len(before_O['Day1'])}) · Day2 {len(before_O['Day2'])}→{len(after_O['Day2'])}"
          f"(+{len(after_O['Day2'])-len(before_O['Day2'])})")
    print(f"   잠정85→교적 이름귀속 {promoted}명 · 잠정 잔여 {prov_left}명(검수필요) · "
          f"members {members_n}·embeddings {emb_n} · attendance 분포 {att_dist}")
    print(f"\n★게이트 PASS. 백업={_BACKUP}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
