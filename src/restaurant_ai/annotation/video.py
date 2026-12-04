"""Annotated video output with codec fallback.

H.264 (``avc1``) is preferred because browsers and VS Code play it; OpenCV
builds without an H.264 encoder fall back to VP8/WebM (also browser-playable)
and finally MPEG-4 Part 2 (``mp4v``, desktop players only).
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import TracebackType

import cv2

from restaurant_ai.camera.types import Image

logger = logging.getLogger(__name__)

CODEC_PREFERENCE: tuple[tuple[str, str], ...] = (
    ("avc1", ".mp4"),
    ("VP80", ".webm"),
    ("mp4v", ".mp4"),
)


class VideoSink:
    def __init__(
        self,
        base_path: Path,
        fps: float,
        size: tuple[int, int],
        codecs: tuple[tuple[str, str], ...] = CODEC_PREFERENCE,
    ) -> None:
        if fps <= 0:
            raise ValueError("fps must be > 0")
        base_path.parent.mkdir(parents=True, exist_ok=True)
        self.size = size
        self.frames = 0
        self.actual_codec: str | None = None
        self._closed = False
        for fourcc, suffix in codecs:
            path = base_path.with_suffix(suffix)
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*fourcc), fps, size)
            if writer.isOpened():
                self._writer = writer
                self.path = path
                self.codec = fourcc
                logger.info("Writing %s (%s, %.2f fps, %dx%d)", path.name, fourcc, fps, *size)
                return
            writer.release()
            path.unlink(missing_ok=True)
        raise RuntimeError(f"No usable video codec among {[c for c, _ in codecs]}")

    def write(self, image: Image) -> None:
        if (image.shape[1], image.shape[0]) != self.size:
            raise ValueError(
                f"frame size {image.shape[1]}x{image.shape[0]} != sink size {self.size}"
            )
        self._writer.write(image)
        self.frames += 1

    def close(self) -> None:
        """Release the writer and record the codec actually written.

        OpenCV silently substitutes the container's default codec when the requested
        FourCC is unknown, so the requested codec is not proof of the written one.
        """
        if self._closed:
            return
        self._writer.release()
        self._closed = True
        capture = cv2.VideoCapture(str(self.path))
        try:
            value = int(capture.get(cv2.CAP_PROP_FOURCC))
        finally:
            capture.release()
        self.actual_codec = (
            "".join(chr((value >> 8 * i) & 0xFF) for i in range(4)) if value else None
        )
        if self.actual_codec and self.actual_codec.lower() != self.codec.lower():
            logger.info("Requested %s, container reports %s", self.codec, self.actual_codec)

    def __enter__(self) -> VideoSink:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
