"""Model weights resolution with integrity verification.

Weights are stored under ``models/<task>/`` (git-ignored). Their SHA-256 hashes
are recorded in ``models/manifest.json`` (committed), so every machine runs
byte-identical models and a corrupted or substituted file is rejected.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path

from restaurant_ai.core.paths import models_dir
from restaurant_ai.detection.config import ModelTask

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
_lock = threading.Lock()


class WeightsIntegrityError(RuntimeError):
    """Raised when a weights file does not match its recorded hash."""


def sha256_of(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _read_manifest(manifest_path: Path) -> dict[str, str]:
    if not manifest_path.is_file():
        return {}
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{manifest_path} must contain a JSON object")
    return {str(k): str(v) for k, v in data.items()}


def _write_manifest(manifest_path: Path, manifest: dict[str, str]) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(manifest.items())), indent=2) + "\n", encoding="utf-8")
    tmp.replace(manifest_path)  # atomic on the same filesystem


def _download(target: Path) -> None:
    """Download official Ultralytics weights directly to ``target``."""
    from ultralytics.utils.downloads import attempt_download_asset

    logger.info("Downloading weights %s", target.name)
    attempt_download_asset(target)
    if not target.is_file():
        raise FileNotFoundError(f"Download of {target.name} failed")


def resolve_weights(
    weights: str,
    task: ModelTask,
    *,
    root: Path | None = None,
    allow_download: bool = True,
    record_new: bool = True,
    subdir: str | None = None,
) -> Path:
    """Return a verified local path for ``weights``.

    Args:
        weights: File name, e.g. ``yolo26s.pt``.
        task: Determines the sub-directory (``models/detect`` vs ``models/pose``).
        root: Models root directory (defaults to ``<project>/models``).
        allow_download: Fetch missing official weights. Disable in production.
        record_new: Record the hash of a file not yet in the manifest (trust on first use).
            Disable in production so only reviewed hashes are accepted.
        subdir: Overrides the task's sub-directory (e.g. ``open_vocab`` for YOLOE).
    """
    if Path(weights).name != weights:
        raise ValueError(f"weights must be a bare file name, got '{weights}'")

    root = root or models_dir()
    subdir = subdir or ("pose" if task is ModelTask.POSE else "detection")
    path = root / subdir / weights
    manifest_path = root / MANIFEST_NAME

    with _lock:
        if not path.is_file():
            if not allow_download:
                raise FileNotFoundError(f"Weights not found and download disabled: {path}")
            path.parent.mkdir(parents=True, exist_ok=True)
            _download(path)

        manifest = _read_manifest(manifest_path)
        key = f"{subdir}/{weights}"
        actual = sha256_of(path)
        expected = manifest.get(key)

        if expected is None:
            if not record_new:
                raise WeightsIntegrityError(f"{key} has no recorded hash in {manifest_path}")
            manifest[key] = actual
            _write_manifest(manifest_path, manifest)
            logger.warning("Recorded new weights hash for %s (trust on first use)", key)
        elif expected != actual:
            raise WeightsIntegrityError(
                f"Hash mismatch for {key}: expected {expected[:12]}…, got {actual[:12]}…"
            )
    return path
