from __future__ import annotations

import json
from pathlib import Path

import pytest

from restaurant_ai.detection import weights as weights_mod
from restaurant_ai.detection.config import ModelTask
from restaurant_ai.detection.weights import WeightsIntegrityError, resolve_weights, sha256_of


def _make(root: Path, rel: str, content: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_first_use_records_hash(tmp_path: Path) -> None:
    path = _make(tmp_path, "detection/m.pt", b"abc")
    assert resolve_weights("m.pt", ModelTask.DETECT, root=tmp_path, allow_download=False) == path
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest == {"detection/m.pt": sha256_of(path)}


def test_pose_uses_pose_dir(tmp_path: Path) -> None:
    _make(tmp_path, "pose/m-pose.pt", b"x")
    path = resolve_weights("m-pose.pt", ModelTask.POSE, root=tmp_path, allow_download=False)
    assert path.parent.name == "pose"


def test_tampered_file_rejected(tmp_path: Path) -> None:
    path = _make(tmp_path, "detection/m.pt", b"original")
    resolve_weights("m.pt", ModelTask.DETECT, root=tmp_path, allow_download=False)
    path.write_bytes(b"tampered")
    with pytest.raises(WeightsIntegrityError, match="Hash mismatch"):
        resolve_weights("m.pt", ModelTask.DETECT, root=tmp_path, allow_download=False)


def test_strict_mode_rejects_unknown(tmp_path: Path) -> None:
    _make(tmp_path, "detection/m.pt", b"abc")
    with pytest.raises(WeightsIntegrityError, match="no recorded hash"):
        resolve_weights(
            "m.pt", ModelTask.DETECT, root=tmp_path, allow_download=False, record_new=False
        )


def test_missing_without_download(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        resolve_weights("m.pt", ModelTask.DETECT, root=tmp_path, allow_download=False)


def test_download_called_for_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_download(target: Path) -> None:
        target.write_bytes(b"downloaded")

    monkeypatch.setattr(weights_mod, "_download", fake_download)
    path = resolve_weights("m.pt", ModelTask.DETECT, root=tmp_path)
    assert path.read_bytes() == b"downloaded"


@pytest.mark.parametrize("bad", ["../evil.pt", "sub/m.pt", "C:/x/m.pt"])
def test_path_traversal_rejected(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match="bare file name"):
        resolve_weights(bad, ModelTask.DETECT, root=tmp_path, allow_download=False)
