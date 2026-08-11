#!/usr/bin/env python3
"""notion_push_attendance.py — 1차 출석 매트릭스를 Notion 출석 DB로 push (멱등·CLI).

부모 FRAR 페이지 아래 출석 DB("FRAR 출석부 2주치")를 만들고(없으면) notion-seed csv 를
이름 기준 upsert 한다(재실행 중복 0). 표준 urllib 만 사용(신규의존 0).

★절대경계(생체0·D-13): 전송 = 이름·교구·목장·직분·Day1·Day2 만(notion_export 화이트리스트).
  임베딩·사진·crop·점수·sha·member_id·교번 전송 0. church.db 무접촉(csv 만 읽음).
★토큰: .env.local 의 NOTION_ATTENDANCE_TOKEN 만 메모리로 읽음. 로그·에러·콘솔에 평문 0.

사용:
  .venv/bin/python scripts/notion_push_attendance.py            # dry-run(기본·쓰기 0)
  .venv/bin/python scripts/notion_push_attendance.py --commit   # 실 push(master+박사 승인 후)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.services import notion_export as nx  # noqa: E402

# 박사 지정 부모 페이지(FRAR). 작업은 이 페이지에만 한정(격리).
PARENT_PAGE_ID = "310c0c90-e9cb-80ac-9caa-d14e6a68212c"
_API = "https://api.notion.com"
_ENV_LOCAL = _ROOT / ".env.local"
_CSV = _ROOT / "data" / "attendance" / "notion-seed-2026-06-15.csv"
_SUMMARY = _ROOT / "data" / "attendance" / "notion-seed-summary.json"
_THROTTLE_SEC = 0.34  # Notion ~3req/s 한도 대비 여유.


def _load_token() -> str:
    """.env.local 에서 NOTION_ATTENDANCE_TOKEN 을 읽는다(값은 반환만·로깅 0)."""
    if not _ENV_LOCAL.exists():
        raise SystemExit("오류: .env.local 이 없습니다(토큰 미설정). 작업 중단.")
    for line in _ENV_LOCAL.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("NOTION_ATTENDANCE_TOKEN"):
            _, _, val = line.partition("=")
            return val.strip().strip('"').strip("'")
    raise SystemExit("오류: .env.local 에 NOTION_ATTENDANCE_TOKEN 이 없습니다.")


class NotionClient:
    """최소 Notion REST 클라이언트(urllib). 모든 에러 메시지에서 토큰을 스크럽한다."""

    def __init__(self, token: str):
        self._token = token

    def _scrub(self, s: str) -> str:
        return s.replace(self._token, "***") if self._token else s

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(_API + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self._token}")
        req.add_header("Notion-Version", nx.NOTION_VERSION)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = self._scrub(e.read().decode("utf-8", "replace"))
            raise RuntimeError(f"Notion API {method} {path} → HTTP {e.code}: {detail}") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"Notion 연결 실패({method} {path}): {self._scrub(str(e.reason))}") from None

    def retrieve_page(self, page_id: str) -> dict:
        return self._request("GET", f"/v1/pages/{page_id}")

    def list_children(self, block_id: str) -> list[dict]:
        out, cursor = [], None
        while True:
            q = f"?start_cursor={cursor}&page_size=100" if cursor else "?page_size=100"
            r = self._request("GET", f"/v1/blocks/{block_id}/children{q}")
            out.extend(r.get("results", []))
            if not r.get("has_more"):
                break
            cursor = r.get("next_cursor")
        return out

    def query_database_names(self, db_id: str) -> dict:
        """DB 의 모든 페이지를 (이름 → page_id)로 모은다(멱등 upsert 키)."""
        names, cursor = {}, None
        while True:
            body = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            r = self._request("POST", f"/v1/databases/{db_id}/query", body)
            for pg in r.get("results", []):
                title = pg.get("properties", {}).get("이름", {}).get("title", [])
                nm = "".join(t.get("plain_text", "") for t in title).strip()
                if nm:
                    names[nm] = pg["id"]
            if not r.get("has_more"):
                break
            cursor = r.get("next_cursor")
        return names

    def create_database(self, payload: dict) -> dict:
        return self._request("POST", "/v1/databases", payload)

    def create_page(self, db_id: str, props: dict) -> dict:
        return self._request("POST", "/v1/pages",
                             {"parent": {"database_id": db_id}, "properties": props})

    def update_page(self, page_id: str, props: dict) -> dict:
        return self._request("PATCH", f"/v1/pages/{page_id}", {"properties": props})

    def rename_database_properties(self, db_id: str, rename_map: dict) -> dict:
        """DB 속성명을 rename 한다(PATCH properties {old:{name:new}}). ★셀 값·옵션 보존(멱등)."""
        props = {old: {"name": new} for old, new in rename_map.items()}
        return self._request("PATCH", f"/v1/databases/{db_id}", {"properties": props})

    def set_database_description(self, db_id: str, text: str) -> dict:
        """DB description 에 노트를 set 한다(멱등 overwrite). DB 는 자식 블록 미지원이라
        잠정 집계 노트는 description 에 둔다(재실행 시 같은 값으로 덮어씀)."""
        return self._request(
            "PATCH", f"/v1/databases/{db_id}",
            {"description": [{"type": "text", "text": {"content": text}}]},
        )


def _page_title(page_obj: dict) -> str:
    for prop in (page_obj.get("properties") or {}).values():
        if prop.get("type") == "title":
            return "".join(t.get("plain_text", "") for t in prop.get("title", [])).strip()
    return "(제목 미확인)"


def _find_database(client: NotionClient, parent_id: str, title: str) -> str | None:
    for child in client.list_children(parent_id):
        if child.get("type") == "child_database":
            t = child.get("child_database", {}).get("title", "")
            if t == title:
                return child["id"]
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", action="store_true",
                    help="실 push(미지정=dry-run·쓰기 0). master+박사 승인 후만.")
    args = ap.parse_args(argv)

    csv_text = _CSV.read_text(encoding="utf-8")
    day_labels = nx.csv_day_labels(csv_text)  # 동적 주차(YYMMDD) 컬럼
    rows = nx.read_seed_csv(csv_text)
    summary = json.loads(_SUMMARY.read_text(encoding="utf-8")) if _SUMMARY.exists() else {}
    token = _load_token()
    client = NotionClient(token)

    print(f"토큰 로드: {nx.mask_secret(token)} (.env.local)")
    print(f"부모 FRAR id: {PARENT_PAGE_ID} · 주차 컬럼(동적): {day_labels}")

    # 부모 격리 확인(접근 가능·제목). 작업은 이 페이지에만 한정.
    parent = client.retrieve_page(PARENT_PAGE_ID)
    print(f"부모 접근 OK — 제목: {_page_title(parent)!r} · 작업 범위=이 페이지 한정")

    db_id = _find_database(client, PARENT_PAGE_ID, nx.DB_TITLE)
    rename_map: dict = {}
    if db_id:
        existing = client.query_database_names(db_id)
        # 레거시 Day1/Day2 → YYMMDD 날짜 라벨 positional rename(셀 값 보존·멱등).
        meta = client._request("GET", f"/v1/databases/{db_id}")
        cur_props = list((meta.get("properties") or {}).keys())
        legacy = sorted((p for p in cur_props if re.fullmatch(r"Day\d+", p)),
                        key=lambda x: int(x[3:]))
        for i, old in enumerate(legacy):
            if i < len(day_labels) and old != day_labels[i] and day_labels[i] not in cur_props:
                rename_map[old] = day_labels[i]
        print(f"기존 DB 재사용: {nx.DB_TITLE!r} (id {db_id}) · 기존 행 {len(existing)}개"
              + (f" · 속성 rename {rename_map}" if rename_map else " · 속성명 최신(rename 불요)"))
    else:
        existing = {}
        print(f"DB 없음 → would-create: {nx.DB_TITLE!r} (부모 FRAR 아래)")

    creates, updates = nx.classify_upsert(set(existing), rows)
    print(f"명단 행 총 {len(rows)} → 신규 생성 {len(creates)} · 갱신 {len(updates)}")
    print(f"전송 필드(생체0): {', '.join(nx.allowed_fields(day_labels))}")
    print(f"미확인 잠정 노트: {nx.provisional_note_text(summary)}")

    if not args.commit:
        print("\n[DRY-RUN] 쓰기 0 — 실제 생성/갱신/rename/노트 안 함. (--commit 은 master+박사 승인 후)")
        return 0

    # ── 실 push(게이트: master+박사 승인 후에만 도달) ─────────────────────────
    db_url = None
    if not db_id:
        db = client.create_database(nx.build_database_payload(PARENT_PAGE_ID, day_labels))
        db_id = db["id"]
        db_url = db.get("url")
        print(f"DB 생성: {db_id} · url {db_url}")
    elif rename_map:
        client.rename_database_properties(db_id, rename_map)
        print(f"속성 rename 완료(셀 값 보존): {rename_map}")
    n_c = n_u = 0
    for r in rows:
        props = nx.build_row_properties(r, day_labels)
        nm = (r.get("이름") or "").strip()
        if nm in existing:
            client.update_page(existing[nm], props)
            n_u += 1
        else:
            client.create_page(db_id, props)
            n_c += 1
        time.sleep(_THROTTLE_SEC)
    note = nx.provisional_note_text(summary)
    client.set_database_description(db_id, note)
    if db_url is None:
        db_url = f"https://www.notion.so/{db_id.replace('-', '')}"
    print(f"[COMMIT] 완료 — 생성 {n_c}·갱신 {n_u}·노트 1. DB id {db_id} · url {db_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
