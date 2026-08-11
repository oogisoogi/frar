#!/usr/bin/env python3
"""download_jeokjeok_photos.py — 디모데 교적사진 갤러리 다운로드 (설계 §2② / J-2).

두 모드:
  • **dry-run(기본)** — 도달성·용량 점검만. 이미지 바디 디스크 저장 0(아래 dry-run 섹션).
  • **--download** — ★실다운로드(J-2 본진). master·박사 승인 하 봉인 해제(2026-06-15).
    495 photo_url 을 GET → 본문 수신 → ★매직넘버 FFD8FF(JPEG) 검증 게이트 → 통과분만
    data/photos_intake/<교구>/jeokjeok/<교적id>_<이름>.jpg 로컬 저장(D-13 로컬 불변).

★매직넘버 게이트(필수): 디모데 핸들러가 Content-Type 을 text/html 로 **오기**한다(dry-run 발견·
  master 확정: 본문 매직넘버 FFD8FFE0=진짜 JPEG). 따라서 Content-Type 은 신뢰하지 않고 **수신
  본문 선두 3바이트 == FF D8 FF** 인 것만 JPEG 으로 인정·저장한다. 아니면 거부(HTML 에러페이지·
  비JPEG)·디스크 저장 안 함·교적 id 리포트. 거짓 데이터 유입(Garbage-in) 차단.

dry-run 본문 미수신 보장(정직 기재):
  HEAD 우선(서버 바디 미응답·스펙) → 실패 시 Range GET bytes=0-0(바디 미read·즉시 close).

★절대경계(양 모드 공통):
  · 외부 **전송** 0 — 인바운드 다운로드만(GET URL 에 실리는 것은 교적 id 뿐, 디모데가 이미 보유).
  · church.db 무접촉 · 생체 **임베딩 0**(J-2 는 파일 저장만 — 임베딩/벡터는 J-3 게이트).
  · 저장물은 data/(gitignore)·D-13 로컬 불변. 멱등(파일 있으면 skip).
  · J-3(import·임베딩)·J-4(자동대조)·J-5(Notion) 절대 미진행 — 각 박사 확인 게이트.

산출 리포트(로컬·data/ gitignore·PII 최소=교적 id 만):
  dry-run = 200/495·비200·Content-Type·예상용량(MB).
  download = 성공 N/495·매직넘버 거부 리스트·교구별 분포·총 용량·skip(멱등)·실패/에러.

사용:
  .venv/bin/python scripts/download_jeokjeok_photos.py                 # dry-run 점검(기본·다운 0)
  .venv/bin/python scripts/download_jeokjeok_photos.py --limit 3       # 표본 N건만(연결 확인용)
  .venv/bin/python scripts/download_jeokjeok_photos.py --download      # ★실다운로드(master·박사 승인)
  .venv/bin/python scripts/download_jeokjeok_photos.py --xls a.xls b.xls
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.services import enrollment  # noqa: E402

# ★봉인 해제(2026-06-15): master·박사 승인 하 J-2 본진(실다운로드) 활성. --download 로만 실행되며
#   매직넘버 FFD8FF 게이트 통과분만 저장한다(아래). 기본 모드는 여전히 dry-run(다운 0).
_REAL_DOWNLOAD_SEALED = False

_INTAKE = _ROOT / "data" / "photos_intake"
_REPORT = _INTAKE / "jeokjeok_probe_report.json"      # dry-run 리포트(교적 id 만)
_DL_REPORT = _INTAKE / "jeokjeok_download_report.json"  # download 리포트(교적 id 만·바디 미기록)
_THROTTLE_SEC = 0.34   # 디모데 서버 예의 — 0.3s+ throttle
_TIMEOUT_SEC = 15.0
_RETRIES = 2           # 일시 실패 재시도 횟수
_UA = "frar-local/J-2 (church photo fetch; inbound only)"
_JPEG_MAGIC = b"\xff\xd8\xff"  # JPEG SOI 마커(FFD8FF). Content-Type 불신·본문 선두로 판정.


def is_jpeg(data: bytes) -> bool:
    """수신 본문이 JPEG 인가 — 선두 3바이트 == FF D8 FF(SOI). Content-Type 무관.

    디모데 핸들러의 text/html 오기를 무시하고 실제 바이트로 판정한다(거짓데이터 차단).
    """
    return len(data) >= 3 and data[:3] == _JPEG_MAGIC


def _safe_name(name: str) -> str:
    """파일명용 이름 정제 — 경로 구분자/제어문자 제거(내부 공백은 보존). Mac/Win 안전."""
    out = (name or "").strip()
    for bad in ("/", "\\", "\x00", ":", "*", "?", '"', "<", ">", "|"):
        out = out.replace(bad, "_")
    return out or "미상"


def _find_xls() -> list[Path]:
    """data/photos_intake/<교구>/<...목록...>.xls 자동 수집(jeokjeok 산출 폴더 제외)."""
    out: list[Path] = []
    if _INTAKE.is_dir():
        for p in sorted(_INTAKE.glob("*/*.xls")):
            if "jeokjeok" in p.parts:
                continue
            out.append(p)
    return out


def _open_no_body(req: urllib.request.Request):
    """요청을 보내되 바디는 절대 read 하지 않는다(헤더만 취득 후 즉시 close)."""
    return urllib.request.urlopen(req, timeout=_TIMEOUT_SEC)


def _probe_one(url: str) -> dict:
    """photo_url 도달성 1건 점검 — HEAD 우선, 실패 시 Range GET bytes=0-0(바디 미수신).

    반환: {status, content_type, content_length, method, error}
    바디는 어떤 경로에서도 read 하지 않는다(디스크/메모리 적재 0).
    """
    last_err: str | None = None
    for attempt in range(_RETRIES + 1):
        # ── 1순위: HEAD(헤더만) ──
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": _UA})
            resp = _open_no_body(req)
            try:
                return {
                    "status": resp.status,
                    "content_type": resp.headers.get("Content-Type"),
                    "content_length": _to_int(resp.headers.get("Content-Length")),
                    "method": "HEAD",
                    "error": None,
                }
            finally:
                resp.close()  # 바디 미read · 연결 정리
        except urllib.error.HTTPError as e:
            # HEAD 미지원(405/501 등) → Range GET 폴백으로 한 번 시도.
            if e.code in (405, 501, 400, 403):
                break_head = True
            else:
                last_err = f"HEAD HTTP {e.code}"
                # 4xx/5xx 자체가 도달성 결과일 수 있음 — 비200으로 기록하고 종료.
                return {
                    "status": e.code,
                    "content_type": e.headers.get("Content-Type") if e.headers else None,
                    "content_length": _to_int(e.headers.get("Content-Length")) if e.headers else None,
                    "method": "HEAD",
                    "error": f"HTTP {e.code}",
                }
            if break_head:
                last_err = f"HEAD unsupported ({e.code})"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = f"HEAD err: {type(e).__name__}: {e}"
            if attempt < _RETRIES:
                time.sleep(_THROTTLE_SEC)
                continue
            # HEAD 연결 자체 실패 — Range GET 폴백 시도로 넘어감.

        # ── 폴백: Range GET bytes=0-0 (바디 미수신·즉시 close) ──
        try:
            req = urllib.request.Request(
                url, method="GET",
                headers={"User-Agent": _UA, "Range": "bytes=0-0"},
            )
            resp = _open_no_body(req)
            try:
                # ★바디 read 안 함 — Content-Range 가 있으면 전체크기, 없으면 Content-Length.
                cr = resp.headers.get("Content-Range")  # 예: "bytes 0-0/12345"
                total = None
                if cr and "/" in cr:
                    tail = cr.rsplit("/", 1)[-1].strip()
                    total = _to_int(tail)
                clen = total if total is not None else _to_int(resp.headers.get("Content-Length"))
                return {
                    "status": resp.status,  # 206(부분) 또는 200(Range 무시)
                    "content_type": resp.headers.get("Content-Type"),
                    "content_length": clen,
                    "method": "RANGE_GET(bytes=0-0)",
                    "error": None,
                }
            finally:
                resp.close()  # 바디 미read · 즉시 폐기
        except urllib.error.HTTPError as e:
            return {
                "status": e.code,
                "content_type": e.headers.get("Content-Type") if e.headers else None,
                "content_length": _to_int(e.headers.get("Content-Length")) if e.headers else None,
                "method": "RANGE_GET(bytes=0-0)",
                "error": f"HTTP {e.code}",
            }
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = f"RANGE err: {type(e).__name__}: {e}"
            if attempt < _RETRIES:
                time.sleep(_THROTTLE_SEC)
                continue

    return {"status": None, "content_type": None, "content_length": None,
            "method": "FAILED", "error": last_err or "unknown"}


def _to_int(v) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _download_one(url: str) -> tuple[int | None, bytes | None, str | None]:
    """photo_url 1건 GET → (status, body|None, error). 재시도 포함. 바디는 메모리만(호출자가 게이트)."""
    last_err: str | None = None
    for attempt in range(_RETRIES + 1):
        try:
            req = urllib.request.Request(url, method="GET", headers={"User-Agent": _UA})
            resp = urllib.request.urlopen(req, timeout=_TIMEOUT_SEC)
            try:
                body = resp.read()
                return resp.status, body, None
            finally:
                resp.close()
        except urllib.error.HTTPError as e:
            return e.code, None, f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = f"{type(e).__name__}: {e}"
            if attempt < _RETRIES:
                time.sleep(_THROTTLE_SEC)
                continue
    return None, None, last_err or "unknown"


def _run_download(members, total_n: int) -> int:
    """★J-2 본진 — 실다운로드(매직넘버 FFD8FF 게이트·멱등·로컬 저장). master·박사 승인 하."""
    if _REAL_DOWNLOAD_SEALED:
        print("✋ 실다운로드가 봉인 상태입니다(_REAL_DOWNLOAD_SEALED=True). 승인 후 해제.")
        return 2

    print(f"★실다운로드(J-2 본진) — 대상 {len(members)}/{total_n}명. 매직넘버 FFD8FF 게이트·멱등·로컬 저장.")
    print("외부전송 0(인바운드)·church.db 무접촉·임베딩 0(파일 저장만)·D-13 로컬 불변.\n")

    saved = 0
    skipped = 0          # 멱등(이미 존재)
    rejected: list[str] = []   # 매직넘버 거부(비JPEG·HTML 에러페이지) 교적 id
    failed: list[dict] = []    # 네트워크/HTTP 실패
    per_dept: dict[str, int] = {}
    saved_bytes = 0
    results: list[dict] = []

    for i, m in enumerate(members, start=1):
        if not m.photo_url or not m.jeokjeok_id:
            failed.append({"jeokjeok_id": m.jeokjeok_id, "error": "photo_url/jeokjeok_id 없음"})
            continue
        dept = m.department or "미상교구"
        out_dir = _INTAKE / dept / "jeokjeok"
        out_path = out_dir / f"{m.jeokjeok_id}_{_safe_name(m.name)}.jpg"

        # ── 멱등: 이미 있으면 skip(다운로드 안 함) ──
        if out_path.exists() and out_path.stat().st_size > 0:
            skipped += 1
            per_dept[dept] = per_dept.get(dept, 0) + 1
            results.append({"jeokjeok_id": m.jeokjeok_id, "result": "skip(존재)"})
            continue

        status, body, err = _download_one(m.photo_url)
        if body is None:
            failed.append({"jeokjeok_id": m.jeokjeok_id, "status": status, "error": err})
            results.append({"jeokjeok_id": m.jeokjeok_id, "result": "fail", "status": status, "error": err})
            time.sleep(_THROTTLE_SEC)
            continue

        # ── ★매직넘버 게이트: FFD8FF 아니면 거부(디스크 저장 안 함) ──
        if not is_jpeg(body):
            rejected.append(m.jeokjeok_id)
            head = body[:4].hex() if body else ""
            results.append({"jeokjeok_id": m.jeokjeok_id, "result": "reject(비JPEG)", "head": head})
            time.sleep(_THROTTLE_SEC)
            continue

        out_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(body)
        saved += 1
        saved_bytes += len(body)
        per_dept[dept] = per_dept.get(dept, 0) + 1
        results.append({"jeokjeok_id": m.jeokjeok_id, "result": "saved", "bytes": len(body)})
        if i % 50 == 0:
            print(f"  …{i}/{len(members)} (저장 {saved}·skip {skipped}·거부 {len(rejected)}·실패 {len(failed)})")
        time.sleep(_THROTTLE_SEC)

    mb = saved_bytes / (1024 * 1024)
    print("\n" + "=" * 60)
    print(f"저장 성공     : {saved}/{len(members)}  (멱등 skip {skipped})")
    print(f"매직넘버 거부 : {len(rejected)}건" + (f" — 교적id {rejected[:30]}{'…' if len(rejected) > 30 else ''}" if rejected else ""))
    print(f"실패/에러     : {len(failed)}건" + (f" — {[f['jeokjeok_id'] for f in failed][:30]}" if failed else ""))
    print(f"교구별 분포   : {per_dept}")
    print(f"총 저장 용량  : {mb:.1f} MB")
    print("★church.db 무접촉 · 생체 임베딩 0(파일 저장만) · 외부전송 0(인바운드) · 저장물 data/ gitignore·D-13")

    summary = {
        "mode": "download", "target": len(members), "parsed_total": total_n,
        "saved": saved, "skipped_idempotent": skipped,
        "rejected_non_jpeg": rejected, "failed": failed,
        "per_dept": per_dept, "saved_total_mb": round(mb, 1), "results": results,
    }
    try:
        _DL_REPORT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n리포트(로컬·gitignore): {_DL_REPORT}")
    except OSError as e:
        print(f"\n(리포트 저장 실패·무해: {e})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="디모데 교적사진 다운로드(dry-run 점검 / --download 본진).")
    ap.add_argument("--xls", nargs="*", help="교구 목록 .xls 경로(생략 시 data/photos_intake 자동).")
    ap.add_argument("--limit", type=int, default=None, help="표본 N건만(연결/스모크 확인용).")
    ap.add_argument("--download", action="store_true",
                    help="★실다운로드(J-2 본진·master/박사 승인). 매직넘버 FFD8FF 게이트·멱등·로컬 저장.")
    args = ap.parse_args()

    xls_paths = [Path(p) for p in args.xls] if args.xls else _find_xls()
    if not xls_paths:
        print("⚠️ .xls 를 찾지 못했습니다(data/photos_intake/<교구>/*.xls).")
        return 1

    # ── 파싱(J-1 파서 재사용·순수·다운 0) ──
    members = []
    for p in xls_paths:
        dept_hint = p.parent.name
        members += enrollment.parse_dimothe_html(p.read_text(encoding="utf-8"), dept_hint=dept_hint)
    total_n = len(members)
    if args.limit:
        members = members[: args.limit]

    if args.download:
        return _run_download(members, total_n)

    print(f"파싱 {total_n}명 (점검 대상 {len(members)}건) · .xls {len(xls_paths)}개")
    print("도달성 점검 시작(HEAD 우선·실패 시 Range GET·바디 미수신·디스크 저장 0)…\n")

    results: list[dict] = []
    n_200 = 0
    n_jpeg = 0
    total_bytes = 0
    methods: dict[str, int] = {}
    non_ok: list[str] = []   # 200/206 아닌 교적 id

    for i, m in enumerate(members, start=1):
        if not m.photo_url or not m.jeokjeok_id:
            non_ok.append(m.jeokjeok_id or f"(이름미상#{i})")
            results.append({"jeokjeok_id": m.jeokjeok_id, "status": None,
                            "error": "photo_url/jeokjeok_id 없음", "method": "SKIP"})
            continue
        r = _probe_one(m.photo_url)
        methods[r["method"]] = methods.get(r["method"], 0) + 1
        ok = r["status"] in (200, 206)
        if ok:
            n_200 += 1
            if r["content_type"] and "image/jpeg" in r["content_type"].lower():
                n_jpeg += 1
            if r["content_length"]:
                total_bytes += r["content_length"]
        else:
            non_ok.append(m.jeokjeok_id)
        # 리포트엔 교적 id·헤더 메타만(이름·바디 미기록)
        results.append({
            "jeokjeok_id": m.jeokjeok_id,
            "status": r["status"], "content_type": r["content_type"],
            "content_length": r["content_length"], "method": r["method"], "error": r["error"],
        })
        if i % 50 == 0:
            print(f"  …{i}/{len(members)} (200/206 {n_200})")
        time.sleep(_THROTTLE_SEC)

    mb = total_bytes / (1024 * 1024)
    print("\n" + "=" * 60)
    print(f"도달(200/206) : {n_200}/{len(members)}")
    print(f"image/jpeg    : {n_jpeg}/{n_200}")
    print(f"예상 총용량   : {mb:.1f} MB (도달분 Content-Length 합)")
    print(f"점검 방식     : {methods}")
    print(f"비200/206     : {len(non_ok)}건" + (f" — 교적id {non_ok[:30]}{'…' if len(non_ok) > 30 else ''}" if non_ok else ""))
    print("★이미지 바디 디스크 저장: 0 (다운로드 0) · church.db/생체 무접촉 · 외부전송 0")

    # 로컬 리포트(gitignore·교적 id 만)
    summary = {
        "probed": len(members), "parsed_total": total_n,
        "reachable_200_206": n_200, "image_jpeg": n_jpeg,
        "estimated_total_mb": round(mb, 1), "methods": methods,
        "non_ok_jeokjeok_ids": non_ok, "results": results,
    }
    try:
        _REPORT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n리포트(로컬·gitignore): {_REPORT}")
    except OSError as e:
        print(f"\n(리포트 저장 실패·무해: {e})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
