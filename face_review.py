"""Local visual continuity warning for one visible lead. Do not persist face vectors."""
from pathlib import Path
import threading

import numpy as np
from PIL import Image, ImageOps


from studio_paths import DATA

MODELS = DATA / "models" / "opencv_face"
_lock = threading.Lock()
_models = None


def _load():
    global _models
    if _models is None:
        import cv2
        detector=cv2.FaceDetectorYN.create(str(MODELS/"face_detection_yunet_2023mar.onnx"),
                                          "", (320,320), 0.80)
        recognizer=cv2.FaceRecognizerSF.create(str(MODELS/"face_recognition_sface_2021dec.onnx"), "")
        _models = detector, recognizer
    return _models


def _detect(portrait, detector):
    portrait.thumbnail((960,960))
    bgr = np.asarray(portrait)[:,:,::-1].copy()
    detector.setInputSize((bgr.shape[1], bgr.shape[0]))
    _, faces = detector.detect(bgr)
    if faces is None or len(faces)!=1 or min(faces[0][2:4])<48:
        return bgr, None
    return bgr, faces[0]


def _feature(image, detector, recognizer):
    with Image.open(image) as raw:
        bgr, face = _detect(ImageOps.exif_transpose(raw).convert("RGB"), detector)
    if face is None:
        return None
    return recognizer.feature(recognizer.alignCrop(bgr, face)).copy()


def crop(reference, dest):
    """Take the detail from the original pixels. Skip ambiguous and already tight portraits."""
    try:
        with Image.open(reference) as raw:
            original = ImageOps.exif_transpose(raw).convert("RGB")
        with _lock:
            preview, face = _detect(original.copy(), _load()[0])
        if face is None or face[3] > preview.shape[0]*.55:
            return False
        scale = original.width / preview.shape[1]
        x,y,w,h = [v*scale for v in face[:4]]
        side = min(round(1.75*max(w,h)),original.width,original.height)
        left = max(0,min(original.width-side,round(x+w/2-side/2)))
        top = max(0,min(original.height-side,round(y+.44*h-side/2)))
        detail = original.crop((left,top,left+side,top+side))
        detail.thumbnail((768,768))
        detail.save(dest)
        return True
    except Exception:
        return False


def check(reference, candidate):
    """OpenCV SFace cosine warning threshold. Never auto-approve based on similarity."""
    try:
        import cv2
        with _lock:
            _load()
            a=_feature(reference,*_models)
            if a is None:
                return "manual"
            b=_feature(candidate,*_models)
            if b is None:
                return "manual"
            similarity=_models[1].match(a,b,cv2.FaceRecognizerSF_FR_COSINE)
            if not np.isfinite(similarity):
                return "manual"
            return "drift" if similarity<0.363 else "similar"
    except Exception:
        # A missing CPU backend must not destroy a completed GPU draft.
        return "unavailable"
