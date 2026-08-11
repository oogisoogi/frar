"""
download_models.py — YuNet/SFace ONNX 모델 다운로드 (OpenCV Zoo, MIT)
사용: python download_models.py
"""
import sys
import urllib.request
from pathlib import Path

# 각 모델은 여러 미러를 순서대로 시도 (LFS 경로가 막힌 환경 대비)
MODELS = {
    "face_detection_yunet_2023mar.onnx": {
        "urls": [
            "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
            "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        ],
        "min_bytes": 100_000,  # 정상 파일 약 230KB
    },
    "face_recognition_sface_2021dec.onnx": {
        "urls": [
            "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
            "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        ],
        "min_bytes": 10_000_000,  # 정상 파일 약 37MB
    },
}

def main():
    out_dir = Path(__file__).parent / "models"
    out_dir.mkdir(exist_ok=True)
    ok = True
    for name, info in MODELS.items():
        dest = out_dir / name
        if dest.exists() and dest.stat().st_size >= info["min_bytes"]:
            print(f"[건너뜀] {name} (이미 존재)")
            continue
        print(f"[다운로드] {name} ...")
        success = False
        for url in info["urls"]:
            try:
                urllib.request.urlretrieve(url, dest)
            except Exception as e:
                print(f"  미러 실패({url.split('/')[2]}): {e}")
                continue
            size = dest.stat().st_size
            if size >= info["min_bytes"]:
                print(f"  완료 ({size/1024/1024:.1f} MB)")
                success = True
                break
            else:
                print(f"  비정상 크기({size} bytes) — 다음 미러 시도")
                dest.unlink(missing_ok=True)
        if not success:
            print(f"  [수동 안내] 아래 주소를 브라우저로 열어 받은 뒤 models/ 폴더에 넣으세요:")
            print(f"    {info['urls'][-1]}")
            ok = False
    if ok:
        print("\n모든 모델 준비 완료. 다음: python benchmark.py --video <예배영상.mp4>")
    else:
        sys.exit(1)

if __name__ == "__main__":
    main()
