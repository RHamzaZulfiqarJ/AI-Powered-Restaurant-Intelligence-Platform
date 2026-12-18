"""Build a ``CameraService`` from configuration with the real models (Module 3.2).

Loads the people (pose) model and, when the camera has a layout, the tabletop object
model and the plate models (Module 4.2); warms them up. Live frames are always
anonymised with the configured privacy filter (``config/privacy.json``). Models are
released when the service stops.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.camera.sources import build_source
from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.open_vocab import OpenVocabDetector
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.layout_discovery import AutoLayoutConfig, load_auto_layout_config
from restaurant_ai.pipeline.config import ServiceConfig, load_service_config
from restaurant_ai.pipeline.service import CameraService
from restaurant_ai.plates import PlateModels, load_plates_config
from restaurant_ai.table_mapping import find_layout
from restaurant_ai.table_mapping.overrides import has_override, load_override

logger = logging.getLogger(__name__)


def auto_layout_path(camera_id: str) -> Path:
    """Where a camera's learned layout evidence is kept (git-ignored)."""
    return data_dir() / "auto_layouts" / f"{camera_id}.json"


def build_service(
    camera_id: str,
    config: ServiceConfig | None = None,
    *,
    timer_scale: float = 1.0,
    processing_fps: float | None = None,
    auto_layout_only: bool = False,
    auto_overrides: dict[str, Any] | None = None,
) -> CameraService:
    """``processing_fps`` overrides the camera's rate (stress tests only);
    ``auto_layout_only`` ignores a hand-drawn layout and discovers the tables;
    ``auto_overrides`` replace automatic-layout settings (profiling only)."""
    config = config or load_service_config()
    camera = load_cameras_config().get(camera_id)
    if processing_fps is not None:
        camera = camera.model_copy(update={"processing_fps": processing_fps})
    layout = None if auto_layout_only else find_layout(camera_id)
    auto = load_auto_layout_config()
    if auto_layout_only:
        auto = auto.model_copy(update={"enabled": True})
    if auto_overrides:
        auto = type(auto).model_validate(auto.model_dump() | auto_overrides)
    auto_layout = auto if layout is None and auto.enabled else None
    if layout is None and auto_layout is None:
        logger.warning("%s: no layout: people counts only, no tables or history", camera_id)
    elif layout is None:
        logger.info("%s: no hand-drawn layout: tables will be discovered automatically", camera_id)
    models = load_models_config()
    privacy_config = load_privacy_config()
    privacy = privacy_config.build_filter() if config.live_frames else None
    candidate_conf = privacy_config.candidate_conf if config.live_frames else None
    detector = YoloDetector(models.people, candidate_conf=candidate_conf)
    wants_objects = layout is not None or auto_layout is not None or has_override(camera_id)
    objects = YoloDetector(models.objects) if wants_objects and models.objects is not None else None
    tables = _table_detector(camera_id, auto_layout)
    plates = _plate_models(camera_id) if wants_objects else None
    try:
        detector.warmup()
        if objects is not None:
            objects.warmup()
        if tables is not None:
            tables.warmup()
        if plates is not None:
            plates.warmup()
        source = build_source(camera)
    except BaseException:
        if plates is not None:
            plates.close()
        if tables is not None:
            tables.close()
        if objects is not None:
            objects.close()
        detector.close()
        raise

    def release() -> None:
        if plates is not None:
            plates.close()
        if tables is not None:
            tables.close()
        if objects is not None:
            objects.close()
        detector.close()

    service = CameraService(
        camera,
        config,
        layout=layout,
        detector=detector,
        object_detector=objects,
        source=source,
        privacy=privacy,
        timer_scale=timer_scale,
        on_close=release,
        auto_layout=auto_layout,
        auto_state_path=auto_layout_path(camera_id),
        table_detector=tables,
        plate_models=plates,
    )
    override = load_override(camera_id)
    if override is not None:  # set by the server (Module 3.10): used until it is cleared
        logger.info("%s: using the layout set by the server", camera_id)
        service.engine.set_layout_override(override, datetime.now(UTC))
    return service


def _table_detector(
    camera_id: str, auto_layout: AutoLayoutConfig | None
) -> OpenVocabDetector | None:
    """The open-vocabulary table detector when tables are discovered; ``None`` (with
    a warning) if it is off or its weights cannot be loaded: discovery then relies on
    the object model's "dining table" alone."""
    if auto_layout is None or not auto_layout.table_detector.enabled:
        return None
    try:
        return OpenVocabDetector(auto_layout.table_detector)
    except Exception as exc:  # offline first run, missing weights...
        logger.warning(
            "%s: open-vocabulary table detector unavailable (%s); tables from "
            "'dining table' detections only",
            camera_id,
            exc,
        )
        return None


def _plate_models(camera_id: str) -> PlateModels | None:
    """The plate detector and classifier (Module 4.2); ``None`` (with a warning) if the
    check is off or the weights cannot be loaded: everything else runs unchanged."""
    config = load_plates_config()
    if not config.enabled:
        return None
    try:
        return PlateModels(config)
    except Exception as exc:  # weights not copied to models/plates/, hash mismatch...
        logger.warning("%s: plate check unavailable (%s)", camera_id, exc)
        return None
