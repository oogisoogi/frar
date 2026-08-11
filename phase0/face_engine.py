"""
face_engine.py — 얼굴 검출/인식 엔진 추상화 계층
v0.4 설계: 기본 엔진 = OpenCV YuNet(검출) + SFace(인식)
엔진 교체 시 FaceEngine 인터페이스만 맞추면 됨 (예: facenet-pytorch)
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

MODELS_DIR = Path(__file__).parent / "models"
YUNET_PATH = MODELS_DIR / "face_detection_yunet_2023mar.onnx"
SFACE_PATH = MODELS_DIR / "face_recognition_sface_2021dec.onnx"


@dataclass
class Face:
    """검출된 얼굴 1개"""
    x: int
    y: int
    w: int
    h: int
    score: float
    raw: np.ndarray = field(repr=False)  # 엔진별 원본 행 (alignCrop 등에 사용)


class FaceEngine(ABC):
    """얼굴 검출·임베딩·비교 인터페이스. 엔진 교체 시 이 클래스만 구현."""

    @abstractmethod
    def detect(self, frame_bgr: np.ndarray) -> list[Face]:
        """프레임에서 얼굴 검출"""

    @abstractmethod
    def embed(self, frame_bgr: np.ndarray, face: Face) -> np.ndarray:
        """얼굴 1개의 임베딩 벡터 추출"""

    @abstractmethod
    def compare(self, emb1: np.ndarray, emb2: np.ndarray) -> float:
        """두 임베딩의 유사도 (높을수록 동일인). 코사인 유사도 기준."""


class OpenCVEngine(FaceEngine):
    """OpenCV 내장 YuNet + SFace. MIT, CPU 전용, GPU 불필요."""

    def __init__(
        self,
        det_model: str | Path = YUNET_PATH,
        rec_model: str | Path = SFACE_PATH,
        score_threshold: float = 0.6,
        nms_threshold: float = 0.3,
        top_k: int = 5000,
    ):
        det_model, rec_model = str(det_model), str(rec_model)
        for p in (det_model, rec_model):
            if not Path(p).exists():
                raise FileNotFoundError(
                    f"모델 파일이 없습니다: {p}\n먼저 `python download_models.py`를 실행하세요."
                )
        # 입력 크기는 프레임마다 setInputSize로 갱신
        self._detector = cv2.FaceDetectorYN.create(
            det_model, "", (320, 320), score_threshold, nms_threshold, top_k
        )
        self._recognizer = cv2.FaceRecognizerSF.create(rec_model, "")
        self._cur_size: tuple[int, int] | None = None

    def detect(self, frame_bgr: np.ndarray) -> list[Face]:
        h, w = frame_bgr.shape[:2]
        if self._cur_size != (w, h):
            self._detector.setInputSize((w, h))
            self._cur_size = (w, h)
        _, rows = self._detector.detect(frame_bgr)
        if rows is None:
            return []
        faces = []
        for r in rows:
            faces.append(
                Face(
                    x=int(r[0]), y=int(r[1]), w=int(r[2]), h=int(r[3]),
                    score=float(r[14]), raw=r,
                )
            )
        return faces

    def embed(self, frame_bgr: np.ndarray, face: Face) -> np.ndarray:
        aligned = self._recognizer.alignCrop(frame_bgr, face.raw)
        feat = self._recognizer.feature(aligned)
        return feat.flatten()

    def compare(self, emb1: np.ndarray, emb2: np.ndarray) -> float:
        return float(
            self._recognizer.match(
                emb1.reshape(1, -1), emb2.reshape(1, -1),
                cv2.FaceRecognizerSF_FR_COSINE,
            )
        )
        # 참고: OpenCV 공식 문서의 SFace 코사인 동일인 기준값은 0.363
        # 실제 임계값은 시범 운영 Ground Truth 실측으로 확정한다.


def iter_video_frames(video_path: str | Path, interval_sec: float):
    """영상에서 interval_sec 간격으로 (시각초, 프레임) 생성"""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise IOError(f"영상을 열 수 없습니다: {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    step = max(1, int(round(fps * interval_sec)))
    idx = 0
    while idx < total:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok:
            break
        yield idx / fps, frame
        idx += step
    cap.release()


def video_meta(video_path: str | Path) -> dict:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise IOError(f"영상을 열 수 없습니다: {video_path}")
    meta = {
        "fps": cap.get(cv2.CAP_PROP_FPS) or 30.0,
        "frames": int(cap.get(cv2.CAP_PROP_FRAME_COUNT)),
        "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
        "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
    }
    meta["duration_sec"] = meta["frames"] / meta["fps"] if meta["fps"] else 0
    cap.release()
    return meta
