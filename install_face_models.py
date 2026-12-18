"""Fetch and verify optional OpenCV weights."""
import hashlib
from pathlib import Path
import tempfile
import urllib.request

from studio_paths import DATA

BASE = "https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/"
FILES = {
    "face_detection_yunet/face_detection_yunet_2023mar.onnx":
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    "face_recognition_sface/face_recognition_sface_2021dec.onnx":
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
}


def install():
    output = DATA / "models" / "opencv_face"
    output.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        target = output / Path(name).name
        if target.exists():
            with target.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise ValueError(f"Unexpected existing file at {target}. Check it before retrying.")
            continue
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            path = Path(tmp) / target.name
            digest = hashlib.sha256()
            with urllib.request.urlopen(BASE + name, timeout=60) as response, path.open("xb") as f:
                if not response.geturl().startswith("https://"):
                    raise ValueError("Insecure redirect")
                while chunk := response.read(1024 * 1024):
                    if f.tell() + len(chunk) > 50 * 1024 * 1024:
                        raise ValueError("Unexpected model size")
                    digest.update(chunk)
                    f.write(chunk)
            if digest.hexdigest() != expected:
                raise ValueError(f"Could not verify {target.name}")
            path.replace(target)
            print("Installed", target.name)


if __name__ == "__main__":
    install()
