"""Choosing cameras at start-up: list the configured ones, find local webcams, and
validate a selection (``main.py`` / ``run_service.py`` ``--camera``).

Every source is an entry in ``config/cameras.json`` (stock clip, webcam, network or
phone camera...). Entries with ``"enabled": true`` run by default; any entry can be
selected by id on the command line, enabled or not.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

import cv2

from restaurant_ai.camera.config import (
    CamerasConfig,
    FileSourceConfig,
    RtspSourceConfig,
    WebcamSourceConfig,
)
from restaurant_ai.core.secrets import MissingSecretError, get_secret
from restaurant_ai.table_mapping import find_layout


class CameraSelectionError(ValueError):
    pass


def select_cameras(config: CamerasConfig, requested: Sequence[str] | None) -> list[str]:
    """The requested camera ids (validated, in order, no repeats) or the enabled ones."""
    known = [c.camera_id for c in config.cameras]
    if not requested:
        enabled = [c.camera_id for c in config.enabled]
        if not enabled:
            raise CameraSelectionError(
                "No camera is enabled in config/cameras.json; choose one with --camera "
                f"({', '.join(known)})"
            )
        return enabled
    unknown = [c for c in requested if c not in known]
    if unknown:
        raise CameraSelectionError(
            f"Unknown camera(s) {', '.join(unknown)}; configured: {', '.join(known)}"
        )
    return list(dict.fromkeys(requested))


def source_problems(config: CamerasConfig, camera_ids: Sequence[str]) -> list[str]:
    """Why a chosen camera cannot start, checked before any model loads: a network
    camera without its URL in ``.env``, a video file that does not exist. Webcams can
    only be checked by opening them (``--find-webcams``)."""
    problems = []
    for camera_id in camera_ids:
        source = config.get(camera_id).source
        if isinstance(source, RtspSourceConfig):
            try:
                get_secret(source.url_env)
            except MissingSecretError:
                problems.append(
                    f"{camera_id}: its stream URL is not set. Add a line to .env, e.g. "
                    f"{source.url_env}=http://192.168.1.23:8080/video"
                )
        elif isinstance(source, FileSourceConfig) and not source.resolved_path().is_file():
            problems.append(f"{camera_id}: video file not found: {source.resolved_path()}")
    return problems


def source_warnings(config: CamerasConfig, camera_ids: Sequence[str]) -> list[str]:
    """Likely mistakes that do not stop the start: an HTTP address without a path is
    usually a phone app's web page, not its video (IP Webcam / DroidCam: ``/video``)."""
    warnings = []
    for camera_id in camera_ids:
        source = config.get(camera_id).source
        if not isinstance(source, RtspSourceConfig):
            continue
        try:
            url = urlsplit(get_secret(source.url_env))
        except MissingSecretError:
            continue
        if url.scheme in ("http", "https") and url.path in ("", "/") and not url.query:
            warnings.append(
                f"{camera_id}: the address has no path, so it is probably the app's web page, "
                f"not its video. Phone apps usually serve video at /video, e.g. "
                f"{url.scheme}://{url.hostname}:{url.port or 80}/video"
            )
    return warnings


def _source_text(camera_source: object) -> tuple[str, str]:
    """(type, detail) without ever revealing a URL or credentials."""
    if isinstance(camera_source, WebcamSourceConfig):
        return "webcam", f"device #{camera_source.index}"
    if isinstance(camera_source, RtspSourceConfig):
        try:
            get_secret(camera_source.url_env)
            state = "set"
        except MissingSecretError:
            state = "NOT SET"
        return "rtsp", f"URL from .env {camera_source.url_env} ({state})"
    if isinstance(camera_source, FileSourceConfig):
        mode = "loop" if camera_source.loop else "once"
        return "file", f"{camera_source.resolved_path().name} ({mode})"
    return "?", ""


def describe_cameras(config: CamerasConfig) -> str:
    """A table of the configured cameras for the terminal."""
    rows = [("id", "runs by default", "source", "detail", "tables", "name")]
    for c in config.cameras:
        kind, detail = _source_text(c.source)
        layout = find_layout(c.camera_id)
        tables = f"{len(layout.tables)}" if layout is not None else "none (counts only)"
        rows.append((c.camera_id, "yes" if c.enabled else "no", kind, detail, tables, c.name))
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    lines = ["  ".join(v.ljust(w) for v, w in zip(r[:5], widths, strict=True)) + "  " + r[5]
             for r in rows]  # fmt: skip
    lines.insert(1, "-" * len(lines[0]))
    lines.append(
        "\nRun by default: the 'yes' rows. Choose others with --camera <id> (repeatable), "
        "e.g. --camera webcam."
    )
    return "\n".join(lines)


@dataclass(frozen=True)
class WebcamProbe:
    index: int
    width: int
    height: int


def probe_webcams(
    max_index: int = 5, opener: Callable[[int], cv2.VideoCapture] | None = None
) -> list[WebcamProbe]:
    """Webcams that open and deliver a frame, by device index (0 = usually built-in)."""
    if opener is None:
        api = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY

        def opener(i: int) -> cv2.VideoCapture:
            return cv2.VideoCapture(i, api)

    found = []
    quiet = cv2.utils.logging.getLogLevel()
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)  # absent devices warn
    try:
        found = _probe(max_index, opener)
    finally:
        cv2.utils.logging.setLogLevel(quiet)
    return found


def _probe(max_index: int, opener: Callable[[int], cv2.VideoCapture]) -> list[WebcamProbe]:
    found = []
    for index in range(max_index + 1):
        capture = opener(index)
        try:
            if not capture.isOpened():
                continue
            ok, frame = capture.read()
            if ok and frame is not None:
                found.append(WebcamProbe(index, int(frame.shape[1]), int(frame.shape[0])))
        finally:
            capture.release()
    return found
