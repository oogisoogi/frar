#!/usr/bin/env python3
"""notion_push_metrics.py — ⑧ 노션 지표 반영(②③④·집계 수치만·멱등). 박사 비전 마지막.

report 단일출처로 ②③④ 지표를 산출(★church.db mode=ro·읽기전용·신규계산0)해 LIVE 노션
DB "FRAR 출석부 2주치"(380c0c90) description 을 ★멱등 갱신(PATCH overwrite)한다.

★생체경계 절대불가: **집계 수치만** 전송 — 이름·member_id·임베딩·사진·점수 0(텍스트에
숫자·라벨만). ★거짓확정0: O=auto+manual_confirmed 확정분만·④는 추정 라벨 명시.
★토큰: .env.local·로그 스크럽(평문 0). dry-run 기본·--commit 시 실 PATCH.

사용: .venv/bin/python scripts/notion_push_metrics.py [--commit]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # noqa: E402
from app.db import init_db, repository as repo  # noqa: E402
from app.security.crypto import Crypto, KeyManager  # noqa: E402
from app.services import report, naming_suggest, notion_export as nx  # noqa: E402
from app.services import attendance_matrix as am  # noqa: E402
from scripts.notion_push_attendance import NotionClient, _load_token, PARENT_PAGE_ID  # noqa: E402


def compute_metrics() -> dict:
    """②③④ + 검수대기 잠정 풀을 read-only 로 산출(report 단일출처·church.db mode=ro).

    주차 라벨(YYMMDD)은 services.date 동적 산출(attendance_matrix.service_days 단일출처).
    """
    conn = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True)
    km = KeyManager(); km.load_active(); crypto = Crypto(km)
    engine = None
    try:
        from app.engine.face_engine import OpenCVEngine
        engine = OpenCVEngine()
    except Exception:
        engine = None
    try:
        days = list(am.service_days(conn))  # [(YYMMDD, ISO)] 동적
        net, svc, pool = {}, {}, {}
        for lab, d in days:
            net[lab] = report.net_attendance(d, d, conn=conn, repo=repo).confirmed_total
            rows = conn.execute(
                "SELECT s.type, COUNT(DISTINCT a.member_id) FROM attendance a "
                "JOIN services s ON a.service_id = s.id WHERE s.date = ? "
                "AND a.status IN ('auto','manual_confirmed') GROUP BY s.id", (d,)).fetchall()
            svc[lab] = {("1부" if "1부" in t else "2부" if "2부" in t else t): int(n) for t, n in rows}
            pool[lab] = conn.execute(
                "SELECT COUNT(DISTINCT a.member_id) FROM attendance a JOIN members m ON a.member_id=m.id "
                "JOIN services s ON a.service_id=s.id WHERE s.date=? AND m.is_provisional=1", (d,)).fetchone()[0]
        thr = float(getattr(config, "MATCH_THRESHOLD", 0.363))
        newcomer = None
        if engine is not None:
            sugg = naming_suggest.suggest_names_for_provisionals(
                conn=conn, repo=repo, crypto=crypto, engine=engine, config=config, top_k=1)
            newcomer = sum(1 for s in sugg if not s.top_candidates or s.top_candidates[0].score < thr)
    finally:
        conn.close()
    return {"day_labels": [l for l, _ in days], "net": net, "svc": svc, "pool": pool,
            "newcomer": newcomer or 0, "newcomer_threshold": thr}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", action="store_true", help="실 PATCH(미지정=dry-run)")
    args = ap.parse_args(argv)

    m = compute_metrics()
    note = nx.build_metrics_note(m)
    print("=== 산출 지표(집계 수치만·생체0) ===")
    print(note)

    token = _load_token()
    client = NotionClient(token)
    print(f"\n토큰: {nx.mask_secret(token)} · 부모 FRAR {PARENT_PAGE_ID}")
    parent = client.retrieve_page(PARENT_PAGE_ID)
    # DB 탐색(멱등)
    db_id = None
    for ch in client.list_children(PARENT_PAGE_ID):
        if ch.get("type") == "child_database" and ch["child_database"].get("title") == nx.DB_TITLE:
            db_id = ch["id"]; break
    if db_id is None:
        print(f"★DB '{nx.DB_TITLE}' 없음 — 먼저 notion_push_attendance --commit 필요."); return 1
    print(f"대상 DB: {nx.DB_TITLE} ({db_id})")

    if not args.commit:
        print("\n[DRY-RUN] description 갱신 안 함(--commit 시 실 PATCH·멱등). 쓰기 0.")
        return 0
    client.set_database_description(db_id, note)
    print(f"\n[COMMIT] DB description 갱신 완료(멱등 overwrite). DB id {db_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
