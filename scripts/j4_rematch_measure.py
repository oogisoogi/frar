"""j4_rematch_measure.py — J-4 영상 재대조 측정(Method B·읽기 전용·라이브 무변경).

★방법 = 기존 검출 person_faces(잠정 exemplar) × 확대된 495 교적 갤러리 재매칭(영상 재검출
안 함). 이유: ⑴멱등 status=done 이 process_service 재처리 차단 ⑵재검출은 잠정 재군집으로
person_faces(생체) 변조 위험 ⑶person_faces 가 이미 영상 검출분 — 확대 갤러리 재대조에 정확·
★생체 무변조. (라이브 church.db 무변경·읽기전용 — 정식18/잠정 생체 byte-identical 자명.)

★거짓확정0 / V2 봉인: 자동 O 임계는 **추정 금지**. 본 스크립트는 *측정·투영*만 한다 —
잠정→교적 최선매칭 점수·마진 분포를 산출하고, 보수 임계 후보별 before/after 출석 인식 수를
투영해 보고한다. **실제 라이브 O-flip 은 박사 임계 확정 후 별도 단계**(여기선 쓰기 0).

산출: ⑴잠정85 → 교적495 최선매칭 점수·마진 분포 ⑵임계 후보별(MATCH_THRESHOLD·0.45·0.50
+마진게이트) 확실/검수필요 분류 ⑶before(18갤러리)/after(495갤러리) Day1/Day2 인식 수 투영.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402
from app.db import init_db, repository as repo  # noqa: E402
from app.security.crypto import Crypto, KeyManager  # noqa: E402

_FAR = "9999-12-31T23:59:59"
_DAY = {"2026-06-07": "Day1", "2026-06-14": "Day2"}


def _norm(v):
    v = np.asarray(v, dtype=np.float64).reshape(-1)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def main() -> int:
    conn = init_db.connect(config.DB_PATH)  # 읽기만 수행(쓰기 0)
    km = KeyManager(); km.load_active()
    crypto = Crypto(km)
    engine_id = "opencv_sface"

    # ── 교적 갤러리(정식 495 중 임베딩 보유 473) 복호 ──
    gal_enc = repo.load_gallery_enc(conn, engine_id, as_of=_FAR)
    G = []  # (member_id, normvec)
    for mid, lst in gal_enc.items():
        for b in lst:
            G.append((int(mid), _norm(crypto.decrypt_embedding(bytes(b)))))
    Gmat = np.vstack([v for _, v in G])
    Gids = np.array([mid for mid, _ in G])
    print(f"교적 갤러리: 정식 {len(gal_enc)}명·{len(G)}벡터")

    # ── 잠정 exemplar 복호 + 잠정별 출석 Day ──
    prov_enc = repo.load_provisional_gallery_enc(conn, engine_id, as_of=_FAR)
    prov_days = {}  # pid -> set(Day)
    for pid, date in conn.execute(
        "SELECT a.member_id, s.date FROM attendance a JOIN members m ON a.member_id=m.id "
        "JOIN services s ON a.service_id=s.id WHERE m.is_provisional=1"):
        prov_days.setdefault(int(pid), set()).add(_DAY.get(date, date))

    # ── 잠정별 최선매칭(member-max)·마진(best-2nd, member 단위) ──
    MT = float(config.MATCH_THRESHOLD)
    MARGIN = float(getattr(config, "MARGIN_THRESHOLD", 0.0))
    results = []  # (pid, best_mid, best, second, margin, days)
    for pid, lst in prov_enc.items():
        exem = [_norm(crypto.decrypt_embedding(bytes(b))) for b in lst]
        if not exem:
            continue
        E = np.vstack(exem)
        sims = E @ Gmat.T  # (Ne, Ng)
        per_face_max = sims.max(axis=0)  # member별 best는 멤버 단위로 집계
        # member 단위 max(같은 member 여러 벡터 → 최고)
        order = np.argsort(-per_face_max)
        seen = {}
        for j in order:
            mid = int(Gids[j])
            if mid not in seen:
                seen[mid] = float(per_face_max[j])
        ranked = sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
        best_mid, best = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else None
        margin = (best - second) if second is not None else None
        results.append((int(pid), best_mid, best, second, margin, prov_days.get(int(pid), set())))

    arr = np.array([r[2] for r in results])
    print(f"\n⑴ 잠정 {len(results)}명 → 교적495 최선매칭 점수 분포:")
    print(f"   중앙값 {np.median(arr):.3f}·평균 {arr.mean():.3f}·max {arr.max():.3f}·min {arr.min():.3f}")
    for t in (0.30, MT, 0.40, 0.45, 0.50, 0.55):
        print(f"   best≥{t:.3f}: {int((arr>=t).sum())}/{len(arr)}")

    # ── ⑵ 임계 후보별 확실(best≥T AND 마진≥MARGIN)/검수필요 + ⑶ before/after Day 인식 ──
    # before(18 갤러리): 기존 확정(auto/manual_confirmed) 정식 × Day
    before_day = {"Day1": set(), "Day2": set()}
    for mid, date in conn.execute(
        "SELECT a.member_id, s.date FROM attendance a JOIN members m ON a.member_id=m.id "
        "JOIN services s ON a.service_id=s.id WHERE a.status IN ('auto','manual_confirmed') AND m.is_provisional=0"):
        before_day.get(_DAY.get(date, date), set()).add(int(mid))
    print(f"\n⑶ before(18갤러리·기존 확정): Day1 {len(before_day['Day1'])} · Day2 {len(before_day['Day2'])}")

    print("\n⑵ 임계 후보별 잠정→교적 자동귀속(확실) / 검수필요 + after Day 인식 투영(마진게이트 포함):")
    print(f"   (마진게이트 MARGIN_THRESHOLD={MARGIN})")
    for T in (MT, 0.40, 0.45, 0.50, 0.55):
        certain = []  # (pid, best_mid, days)
        review = 0
        for pid, bmid, best, second, margin, days in results:
            margin_ok = (margin is None) or (margin >= MARGIN)
            if best >= T and margin_ok:
                certain.append((pid, bmid, days))
            else:
                review += 1
        # after Day = before ∪ (확실 잠정의 귀속 formal by Day)
        after = {"Day1": set(before_day["Day1"]), "Day2": set(before_day["Day2"])}
        attributed_formals = set()
        for pid, bmid, days in certain:
            attributed_formals.add(bmid)
            for d in days:
                if d in after:
                    after[d].add(bmid)
        print(f"   T={T:.3f}: 확실(자동귀속) {len(certain)}명·검수필요 {review}명 · "
              f"귀속 distinct 교적 {len(attributed_formals)} · "
              f"after Day1 {len(after['Day1'])}(+{len(after['Day1'])-len(before_day['Day1'])}) "
              f"Day2 {len(after['Day2'])}(+{len(after['Day2'])-len(before_day['Day2'])})")

    conn.close()
    print("\n★측정만(라이브 church.db 무변경·쓰기0). 자동 O-flip 임계는 박사 확정 대기(거짓확정0·V2봉인).")
    print("※대리 측정 — 정면 교적사진 vs 영상 각도 도메인갭 실재. 확정 임계=박사.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
