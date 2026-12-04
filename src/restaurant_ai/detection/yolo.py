"""Ultralytics YOLO wrapper returning framework-independent :mod:`types`.

One :class:`YoloDetector` instance owns one model. The Ultralytics predictor
keeps internal state and is not thread-safe, so calls are serialised with a lock.
"""

from __future__ import annotations

import gc
import logging
import threading
from collections.abc import Sequence
from typing import Any

import numpy as np
import numpy.typing as npt

from restaurant_ai.detection.config import ModelSpec, ModelTask
from restaurant_ai.detection.types import (
    BoundingBox,
    Detection,
    DetectionResult,
    InferenceTiming,
    Keypoints,
)
from restaurant_ai.detection.weights import resolve_weights

logger = logging.getLogger(__name__)

Frame = npt.NDArray[np.uint8]


def resolve_device(requested: str) -> str:
    """Map 'auto' to the best available device and validate explicit CUDA requests."""
    import torch

    if requested == "auto":
        return "cuda:0" if torch.cuda.is_available() else "cpu"
    if requested.startswith("cuda") and not torch.cuda.is_available():
        raise RuntimeError(f"Device '{requested}' requested but CUDA is not available")
    return requested


def split_by_confidence(
    detections: Sequence[Detection], conf: float
) -> tuple[tuple[Detection, ...], tuple[Detection, ...]]:
    """Split into (``confidence >= conf``, below ``conf``), preserving order."""
    return (
        tuple(d for d in detections if d.confidence >= conf),
        tuple(d for d in detections if d.confidence < conf),
    )


class YoloDetector:
    """Loads a YOLO detect/pose model and runs inference on BGR frames."""

    def __init__(
        self,
        spec: ModelSpec,
        *,
        allow_download: bool = True,
        candidate_conf: float | None = None,
    ) -> None:
        """``candidate_conf``: also return detections scored in ``[candidate_conf, spec.conf)``
        as :attr:`DetectionResult.candidates` (used for face anonymisation only). Counted
        detections are unchanged: NMS never lets a lower-scored box suppress a higher one.
        """
        from ultralytics.models.yolo.model import YOLO

        if candidate_conf is not None and not 0.0 < candidate_conf < 1.0:
            raise ValueError(f"candidate_conf must be in (0, 1), got {candidate_conf}")
        self.spec = spec
        self.candidate_conf = (
            candidate_conf if candidate_conf is not None and candidate_conf < spec.conf else None
        )
        self.device = resolve_device(spec.device)
        self.half = spec.half and self.device.startswith("cuda")
        if spec.half and not self.half:
            logger.warning("FP16 requested on %s; falling back to FP32", self.device)

        self.weights_path = resolve_weights(spec.weights, spec.task, allow_download=allow_download)
        self._model: Any = YOLO(str(self.weights_path), task=spec.task.value)
        self._lock = threading.Lock()
        self._class_names: dict[int, str] = dict(self._model.names)
        logger.info(
            "Loaded %s on %s (nms_free=%s, half=%s)",
            spec.name,
            self.device,
            spec.nms_free,
            self.half,
        )

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def class_names(self) -> dict[int, str]:
        return dict(self._class_names)

    def _predict_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "imgsz": self.spec.imgsz,
            "conf": self.candidate_conf if self.candidate_conf is not None else self.spec.conf,
            "iou": self.spec.iou,
            "max_det": self.spec.max_det,
            "classes": list(self.spec.classes) if self.spec.classes is not None else None,
            "device": self.device,
            "verbose": False,
        }
        if self.half:
            kwargs["quantize"] = 16
        if self.spec.nms_free:
            kwargs["nms"] = False  # select the one-to-one (end-to-end) head
        return kwargs

    def close(self) -> None:
        """Release the model and its GPU memory deterministically (idempotent).

        Long-running services and CLIs call this before exit so CUDA resources are not
        torn down implicitly during interpreter shutdown, alongside other native libraries.
        """
        import torch

        with self._lock:
            if self._model is None:
                return
            self._model = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
        logger.info("Released %s", self.name)

    def warmup(self, width: int = 1280, height: int = 720, runs: int = 3) -> None:
        """Run dummy inferences so CUDA kernels/cuDNN autotuning don't skew the first real frame."""
        dummy = np.zeros((height, width, 3), dtype=np.uint8)
        for _ in range(runs):
            self.predict(dummy)

    def predict(self, frame: Frame) -> DetectionResult:
        """Run inference on one BGR ``uint8`` frame of shape (H, W, 3)."""
        if frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
            raise ValueError(f"Expected BGR uint8 (H, W, 3) frame, got {frame.dtype} {frame.shape}")

        with self._lock:
            if self._model is None:
                raise RuntimeError(f"{self.name} has been closed")
            results = list(self._model.predict(source=frame, **self._predict_kwargs()))
        if len(results) != 1:
            raise RuntimeError(f"Expected 1 result for 1 frame, got {len(results)}")
        result = results[0]
        return self._convert(result, frame.shape[1], frame.shape[0])

    def _convert(self, result: Any, width: int, height: int) -> DetectionResult:
        boxes = result.boxes
        xyxy = boxes.xyxy.cpu().numpy() if boxes is not None else np.empty((0, 4))
        confs = boxes.conf.cpu().numpy() if boxes is not None else np.empty(0)
        classes = boxes.cls.cpu().numpy().astype(int) if boxes is not None else np.empty(0, int)

        kp_xy: npt.NDArray[np.float32] | None = None
        kp_conf: npt.NDArray[np.float32] | None = None
        if self.spec.task is ModelTask.POSE and result.keypoints is not None:
            kp_xy = result.keypoints.xy.cpu().numpy().astype(np.float32)
            raw_conf = result.keypoints.conf
            kp_conf = (
                raw_conf.cpu().numpy().astype(np.float32)
                if raw_conf is not None
                else np.ones(kp_xy.shape[:2], dtype=np.float32)
            )

        detections: list[Detection] = []
        for i in range(len(confs)):
            x1, y1, x2, y2 = (float(v) for v in xyxy[i])
            keypoints = (
                Keypoints(xy=kp_xy[i], confidence=kp_conf[i])
                if kp_xy is not None and kp_conf is not None
                else None
            )
            class_id = int(classes[i])
            detections.append(
                Detection(
                    class_id=class_id,
                    class_name=self._class_names.get(class_id, str(class_id)),
                    confidence=float(confs[i]),
                    box=BoundingBox(x1, y1, max(x1, x2), max(y1, y2)),
                    keypoints=keypoints,
                )
            )

        speed = result.speed or {}
        timing = InferenceTiming(
            preprocess_ms=float(speed.get("preprocess", 0.0)),
            inference_ms=float(speed.get("inference", 0.0)),
            postprocess_ms=float(speed.get("postprocess", 0.0)),
        )
        confident, candidates = split_by_confidence(detections, self.spec.conf)
        return DetectionResult(
            detections=confident,
            candidates=candidates,
            image_width=width,
            image_height=height,
            timing=timing,
            model_name=self.name,
        )
