"""The two plate models (Module 4.2): a plate detector and a has-food / empty classifier.

Both are our own fine-tuned YOLO26 weights in ``models/plates/`` (git-ignored, hashes in
``models/manifest.json``); they are never downloaded. One :class:`PlateModels` serves one
camera; calls are serialised with a lock (the Ultralytics predictor is not thread-safe).
"""

from __future__ import annotations

import gc
import logging
import threading
from collections.abc import Sequence
from typing import Any, Protocol

import numpy as np

from restaurant_ai.camera.types import Image
from restaurant_ai.detection.config import ModelTask
from restaurant_ai.detection.weights import resolve_weights
from restaurant_ai.detection.yolo import resolve_device
from restaurant_ai.plates.config import PlatesConfig

logger = logging.getLogger(__name__)

WEIGHTS_DIR = "plates"
EMPTY_CLASS = "empty"

# x1, y1, x2, y2, confidence in the pixels of the image given
PlateBox = tuple[float, float, float, float, float]


class PlateModel(Protocol):
    """What the plate check needs from the models (fakes in tests)."""

    def detect(self, crops: Sequence[Image]) -> list[list[PlateBox]]:
        """Plates in each crop, in that crop's pixels."""
        ...

    def classify(self, crops: Sequence[Image]) -> list[float]:
        """P(empty) of each plate crop."""
        ...


class PlateModels:
    def __init__(self, config: PlatesConfig, *, record_new: bool = True) -> None:
        from ultralytics.models.yolo.model import YOLO

        self.config = config
        self.device = resolve_device(config.device)
        det_path = resolve_weights(
            config.detector_weights, ModelTask.DETECT, subdir=WEIGHTS_DIR,
            allow_download=False, record_new=record_new,
        )  # fmt: skip
        cls_path = resolve_weights(
            config.classifier_weights, ModelTask.DETECT, subdir=WEIGHTS_DIR,
            allow_download=False, record_new=record_new,
        )  # fmt: skip
        self._detector: Any = YOLO(str(det_path), task="detect")
        self._classifier: Any = YOLO(str(cls_path), task="classify")
        names = dict(self._classifier.names)
        empty = [k for k, v in names.items() if v == EMPTY_CLASS]
        if len(empty) != 1 or len(names) != 2:
            raise ValueError(f"{cls_path.name}: expected classes has_food/empty, got {names}")
        self._empty = int(empty[0])
        self._lock = threading.Lock()
        logger.info(
            "Loaded plate models %s + %s on %s",
            config.detector_weights, config.classifier_weights, self.device,
        )  # fmt: skip

    @property
    def name(self) -> str:
        return f"{self.config.detector_weights}+{self.config.classifier_weights}"

    def detect(self, crops: Sequence[Image]) -> list[list[PlateBox]]:
        if not crops:
            return []
        with self._lock:
            if self._detector is None:
                raise RuntimeError("plate models have been closed")
            results = self._detector.predict(
                list(crops), imgsz=self.config.detect_imgsz, conf=self.config.detect_conf,
                device=self.device, verbose=False,
            )  # fmt: skip
        out: list[list[PlateBox]] = []
        for r in results:
            boxes = r.boxes
            if boxes is None or len(boxes) == 0:
                out.append([])
                continue
            xyxy = boxes.xyxy.cpu().numpy()
            conf = boxes.conf.cpu().numpy()
            found: list[PlateBox] = []
            for (x1, y1, x2, y2), c in zip(xyxy.tolist(), conf.tolist(), strict=True):
                found.append((float(x1), float(y1), float(x2), float(y2), float(c)))
            out.append(found)
        return out

    def classify(self, crops: Sequence[Image]) -> list[float]:
        if not crops:
            return []
        with self._lock:
            if self._classifier is None:
                raise RuntimeError("plate models have been closed")
            results = self._classifier.predict(
                list(crops), imgsz=self.config.classify_imgsz, device=self.device, verbose=False
            )
        return [float(r.probs.data[self._empty]) for r in results]

    def warmup(self, runs: int = 2) -> None:
        crop = np.zeros((320, 480, 3), np.uint8)
        plate = np.zeros((96, 96, 3), np.uint8)
        for _ in range(runs):
            self.detect([crop, crop])
            self.classify([plate, plate])

    def close(self) -> None:
        """Release both models and their GPU memory (idempotent)."""
        import torch

        with self._lock:
            if self._detector is None:
                return
            self._detector = self._classifier = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
        logger.info("Released plate models")
