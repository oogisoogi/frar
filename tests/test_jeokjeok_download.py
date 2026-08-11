"""test_jeokjeok_download.py — J-2 교적사진 다운로드 매직넘버 게이트 회귀.

★핵심 게이트(설계 §2②·master 확정): 디모데 핸들러가 Content-Type 을 text/html 로 오기하므로
  Content-Type 은 신뢰하지 않고 **수신 본문 선두 3바이트 == FF D8 FF(JPEG SOI)** 인 것만 저장한다.
  HTML 에러페이지·비JPEG(PNG/GIF/빈 바디)는 거부 → 거짓데이터 유입(Garbage-in) 차단.

순수 함수(is_jpeg) 단위검증만 — 네트워크 0·디스크 0·church.db 무접촉.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "download_jeokjeok_photos.py"

# scripts/ 는 패키지가 아니라 파일 경로로 직접 로드(모듈 import 부작용 없음·main 미실행).
_spec = importlib.util.spec_from_file_location("dl_jeokjeok", _SCRIPT)
dl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dl)


# 합성 픽스처(실 PII·실 이미지 0) — 매직넘버 선두 바이트만으로 충분.
_JPEG_JFIF = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01" + b"\x00" * 40   # 디모데 실 응답 형태
_JPEG_EXIF = b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00" + b"\x00" * 40
_HTML_ERR = b"<html><head><title>error</title></head><body>not found</body></html>"
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
_GIF = b"GIF89a" + b"\x00" * 40
_EMPTY = b""
_SHORT = b"\xff\xd8"  # 2바이트(불충분)


def test_real_jpeg_accepted():
    """진짜 JPEG(JFIF/Exif·FFD8FF 선두) = 통과."""
    assert dl.is_jpeg(_JPEG_JFIF) is True
    assert dl.is_jpeg(_JPEG_EXIF) is True


def test_html_error_page_rejected():
    """디모데가 text/html 오기해도 본문이 HTML 이면 거부(거짓데이터 차단)."""
    assert dl.is_jpeg(_HTML_ERR) is False


def test_other_image_formats_rejected():
    """PNG·GIF 등 비JPEG 거부(SFace/YuNet JPEG 파이프라인 정합·게이트 엄격)."""
    assert dl.is_jpeg(_PNG) is False
    assert dl.is_jpeg(_GIF) is False


def test_empty_and_short_body_rejected():
    """빈 바디·3바이트 미만 = 거부(IndexError 없이 안전)."""
    assert dl.is_jpeg(_EMPTY) is False
    assert dl.is_jpeg(_SHORT) is False


def test_magic_constant_is_ffd8ff():
    """매직넘버 상수가 FF D8 FF(JPEG SOI) 인지 박제."""
    assert dl._JPEG_MAGIC == b"\xff\xd8\xff"


def test_safe_name_sanitizes_path_separators():
    """파일명 정제 — 경로 구분자/금지문자 제거, 내부 공백 보존."""
    assert dl._safe_name("사 아") == "사 아"            # 내부 공백 보존
    assert "/" not in dl._safe_name("a/b")
    assert "\\" not in dl._safe_name("a\\b")
    assert dl._safe_name("") == "미상"
