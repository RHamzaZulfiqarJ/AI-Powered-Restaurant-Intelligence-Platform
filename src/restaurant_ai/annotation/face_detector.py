"""YuNet face detector (OpenCV model zoo, MIT licence).

Used as a second, independent source of face regions for anonymisation, so a
face is blurred even when the pose model missed the person.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from restaurant_ai.camera.types import Image
from restaurant_ai.core.paths import models_dir
from restaurant_ai.detection.types import BoundingBox
from restaurant_ai.detection.weights import WeightsIntegrityError, sha256_of

YUNET_FILE = "face_detection_yunet_2023mar.onnx"
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
YUNET_URL = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)


class YuNetFaceDetector:
    def __init__(
        self,
        score_threshold: float = 0.6,
        model_path: Path | None = None,
        max_width: int | None = None,
    ) -> None:
        """``max_width``: downscale wider frames before detection (speed vs. tiny faces)."""
        if max_width is not None and max_width < 160:
            raise ValueError("max_width must be >= 160")
        self.max_width = max_width
        path = model_path or models_dir() / "privacy" / YUNET_FILE
        if not path.is_file():
            raise FileNotFoundError(f"YuNet model missing: {path} (download from {YUNET_URL})")
        if sha256_of(path) != YUNET_SHA256:
            raise WeightsIntegrityError(f"YuNet hash mismatch: {path}")
        self.score_threshold = score_threshold
        self._detector = cv2.FaceDetectorYN.create(str(path), "", (320, 320), score_threshold)
        self._lock = threading.Lock()  # the OpenCV detector object is stateful (input size)

    def detect(self, image: Image) -> list[BoundingBox]:
        height, width = image.shape[:2]
        scale = 1.0
        work: Image = image
        if self.max_width is not None and width > self.max_width:
            scale = self.max_width / width
            resized = cv2.resize(
                image, (self.max_width, round(height * scale)), interpolation=cv2.INTER_AREA
            )
            work = np.asarray(resized, dtype=np.uint8)
        with self._lock:
            self._detector.setInputSize((work.shape[1], work.shape[0]))
            # The stubs declare an array, but OpenCV returns None when no face is found.
            faces: Any = self._detector.detect(work)[1]
        if faces is None:
            return []
        boxes = []
        for face in faces:
            x, y, w, h = (float(v) / scale for v in face[:4])
            x1, y1 = max(0.0, x), max(0.0, y)
            x2, y2 = min(float(width), x + w), min(float(height), y + h)
            if x2 > x1 and y2 > y1:
                boxes.append(BoundingBox(x1, y1, x2, y2))
        return boxes

    def count(self, image: Image) -> int:
        return len(self.detect(image))
