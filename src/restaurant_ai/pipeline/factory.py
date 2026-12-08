"""Build a ``CameraService`` from configuration with the real models (Module 3.2).

Loads the people (pose) model and, when the camera has a layout, the tabletop object
model; warms both up. Live frames are always anonymised with the configured privacy
filter (``config/privacy.json``). Models are released when the service stops.
"""

from __future__ import annotations

import logging

from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.camera.sources import build_source
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.pipeline.config import ServiceConfig, load_service_config
from restaurant_ai.pipeline.service import CameraService
from restaurant_ai.table_mapping import find_layout

logger = logging.getLogger(__name__)


def build_service(
    camera_id: str,
    config: ServiceConfig | None = None,
    *,
    timer_scale: float = 1.0,
    processing_fps: float | None = None,
) -> CameraService:
    """``processing_fps`` overrides the camera's rate (stress tests only)."""
    config = config or load_service_config()
    camera = load_cameras_config().get(camera_id)
    if processing_fps is not None:
        camera = camera.model_copy(update={"processing_fps": processing_fps})
    layout = find_layout(camera_id)
    if layout is None:
        logger.warning("%s: no layout: people counts only, no tables or history", camera_id)
    models = load_models_config()
    privacy_config = load_privacy_config()
    privacy = privacy_config.build_filter() if config.live_frames else None
    candidate_conf = privacy_config.candidate_conf if config.live_frames else None
    detector = YoloDetector(models.people, candidate_conf=candidate_conf)
    objects = (
        YoloDetector(models.objects) if layout is not None and models.objects is not None else None
    )
    try:
        detector.warmup()
        if objects is not None:
            objects.warmup()
        source = build_source(camera)
    except BaseException:
        if objects is not None:
            objects.close()
        detector.close()
        raise

    def release() -> None:
        if objects is not None:
            objects.close()
        detector.close()

    return CameraService(
        camera,
        config,
        layout=layout,
        detector=detector,
        object_detector=objects,
        source=source,
        privacy=privacy,
        timer_scale=timer_scale,
        on_close=release,
    )
