"""Open-vocabulary table detector (Module 3.5): finds *any kind of table*.

The COCO object model knows a single table category, "dining table", so office desks,
counters and coffee tables are often missed. YOLOE detects whatever it is told in plain
words: it is prompted once, at start-up, with the table words of
``config/auto_layout.json`` (``table_detector.prompts``), and every detection is
reported as class ``table`` for the automatic layout.

Weights live in ``models/open_vocab/`` with their SHA-256 in ``models/manifest.json``
(the same integrity check as the other models).

**Prompt embeddings are cached** next to the weights
(``<weights>.prompts-<hash>.pt``, a few kB). Computing them needs a 254 MB text
encoder (``mobileclip2_b.ts``) that Ultralytics downloads into the working folder;
with the cache, the encoder is needed only when the prompts or the weights change.
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.camera.types import Image
from restaurant_ai.detection.config import ModelTask
from restaurant_ai.detection.types import BoundingBox, Detection, DetectionResult, InferenceTiming
from restaurant_ai.detection.weights import resolve_weights
from restaurant_ai.detection.yolo import resolve_device

logger = logging.getLogger(__name__)

TABLE = "table"  # the class name every prompt is reported as
TABLE_CLASS_ID = 1000  # outside the COCO ids, so it never collides with them


class TableDetectorConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    weights: str = Field(default="yoloe-26s-seg.pt", pattern=r"^yoloe-[\w.-]+\.pt$")
    prompts: tuple[str, ...] = Field(
        default=("table", "dining table", "desk", "coffee table", "counter"), min_length=1
    )
    imgsz: int = Field(default=960, ge=32, le=4096, multiple_of=32)
    conf: float = Field(default=0.15, ge=0.0, le=1.0)
    iou: float = Field(default=0.5, ge=0.0, le=1.0)
    max_det: int = Field(default=100, ge=1)
    device: str = "auto"
    half: bool = False

    @property
    def name(self) -> str:
        return f"{self.weights.rsplit('.', 1)[0]}@{self.imgsz}[{len(self.prompts)} prompts]"


def embeddings_path(weights: Path, prompts: list[str]) -> Path:
    """Cache file for these prompts and these weights (changing either makes a new one)."""
    key = json.dumps({"weights": weights.name, "prompts": prompts}, sort_keys=True)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return weights.with_name(f"{weights.stem}.prompts-{digest}.pt")


def prompt_embeddings(model: Any, prompts: list[str], weights: Path) -> Any:
    """The text embeddings of ``prompts``: from the cache, else computed with the text
    encoder (``model.get_text_pe``) and saved for the next start."""
    import torch

    path = embeddings_path(weights, prompts)
    if path.exists():
        try:
            cached = torch.load(path, map_location="cpu", weights_only=True)
            if isinstance(cached, torch.Tensor) and cached.shape[-2] == len(prompts):
                return cached
            logger.warning("Ignoring %s: it does not match the prompts", path.name)
        except Exception as exc:  # a damaged file is rebuilt, never fatal
            logger.warning("Ignoring %s (%s)", path.name, exc)
    embeddings = model.get_text_pe(prompts)
    try:
        tmp = path.with_suffix(".tmp")
        torch.save(embeddings.detach().cpu(), tmp)
        tmp.replace(path)
        logger.info("Saved the prompt embeddings to %s", path.name)
    except OSError as exc:
        logger.warning("Cannot save the prompt embeddings (%s)", exc)
    return embeddings


class OpenVocabDetector:
    """YOLOE prompted with table words; ``predict`` returns ``table`` detections."""

    def __init__(self, config: TableDetectorConfig, *, allow_download: bool = True) -> None:
        from ultralytics.models.yolo.model import YOLOE

        self.config = config
        self.device = resolve_device(config.device)
        self.half = config.half and self.device.startswith("cuda")
        self.weights_path = resolve_weights(
            config.weights, ModelTask.DETECT, subdir="open_vocab", allow_download=allow_download
        )
        model: Any = YOLOE(str(self.weights_path))
        prompts = list(config.prompts)
        model.set_classes(prompts, prompt_embeddings(model, prompts, self.weights_path))
        self._model: Any = model
        self._lock = threading.Lock()
        logger.info("Loaded %s on %s: %s", config.name, self.device, ", ".join(prompts))

    @property
    def name(self) -> str:
        return self.config.name

    def warmup(self, width: int = 1280, height: int = 720, runs: int = 2) -> None:
        dummy = np.zeros((height, width, 3), dtype=np.uint8)
        for _ in range(runs):
            self.predict(dummy)

    def predict(self, frame: Image) -> DetectionResult:
        if frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
            raise ValueError(f"Expected BGR uint8 (H, W, 3) frame, got {frame.dtype} {frame.shape}")
        cfg = self.config
        kwargs: dict[str, Any] = {
            "imgsz": cfg.imgsz, "conf": cfg.conf, "iou": cfg.iou, "max_det": cfg.max_det,
            "device": self.device, "verbose": False,
        }  # fmt: skip
        if self.half:  # Ultralytics 8.4 replaced the deprecated 'half' with 'quantize'
            kwargs["quantize"] = 16
        with self._lock:
            if self._model is None:
                raise RuntimeError(f"{self.name} has been closed")
            results = list(self._model.predict(source=frame, **kwargs))
        return to_result(results[0], frame.shape[1], frame.shape[0], self.name)

    def close(self) -> None:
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


def to_result(result: Any, width: int, height: int, model_name: str) -> DetectionResult:
    """Ultralytics result → ``table`` detections (the matched prompt is not kept: a desk
    and a dining table are both tables to the layout)."""
    boxes = result.boxes
    xyxy = boxes.xyxy.cpu().numpy() if boxes is not None else np.empty((0, 4))
    confs = boxes.conf.cpu().numpy() if boxes is not None else np.empty(0)
    detections = tuple(
        Detection(
            class_id=TABLE_CLASS_ID,
            class_name=TABLE,
            confidence=float(confs[i]),
            box=BoundingBox(
                float(x1), float(y1), max(float(x1), float(x2)), max(float(y1), float(y2))
            ),
        )
        for i, (x1, y1, x2, y2) in enumerate(xyxy)
    )
    speed = result.speed or {}
    timing = InferenceTiming(
        preprocess_ms=float(speed.get("preprocess", 0.0)),
        inference_ms=float(speed.get("inference", 0.0)),
        postprocess_ms=float(speed.get("postprocess", 0.0)),
    )
    return DetectionResult(detections, width, height, timing, model_name)
