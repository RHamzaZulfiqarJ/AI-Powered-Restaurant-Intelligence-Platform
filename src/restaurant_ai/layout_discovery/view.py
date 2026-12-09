"""Has the camera been moved? (Module 3.5)

A table layout belongs to one view. When the camera is turned, the tables in the
picture are different and the old layout must go (without this, an unseen table is
kept for ``remove_after_s``, because guests hide the tables they sit at).

**Geometry, not appearance.** Distinctive points (ORB corners) of the background are
matched between the reference view and the current frame, and the camera's movement
is estimated from them (shift, turn, zoom; RANSAC). People are masked out. Local
changes (guests, a screen, light, sensor noise, compression) do not move the room's
corners, so they do not look like a moved camera.

A first version compared pictures by correlation; it was tuned on the stock clips and
on the user's phone (a plain office) it declared a new view every 11-13 s, clearing
the layout each time (2026-12-08). Measured with this version:

* fixed camera with busy guests (4385): 207-284 points agree, shift 0.0, turn 0.1 deg;
* pans of 2-40 % and turns of 3-30 deg: measured exactly;
* another scene: 5 of 800 points match;
* a third of the brightness, sensor noise, a low-quality 640x360 JPEG: no movement;
* a close-up filled by people (12933): only 13-22 points, and they give nonsense
  estimates; hence the minimum evidence below (no decision rather than a guess).

Each check gives one verdict:

* ``same``: >= ``min_inliers`` points agree on a movement within the limits;
* ``moved``: >= ``min_inliers`` points agree on a larger shift, turn or zoom;
* ``different``: both pictures are rich in points (``rich``) yet almost none match;
* ``unsure``: anything else (little detail, a crowd in front): never acts.

The view counts as changed after ``confirm`` checks in a row that are ``moved`` or
``different``. ``change`` is the check that decided it: after a ``moved`` view it
carries the movement (``matrix``, in image fractions), so the layout can follow the
camera instead of being learned again (a phone held by hand moved 5-51 % and every
move had erased the layout, 2026-12-09).
"""

from __future__ import annotations

import base64
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

from restaurant_ai.camera.types import Image
from restaurant_ai.detection.types import Detection

WORK_WIDTH = 640
Gray = npt.NDArray[np.uint8]


@dataclass(frozen=True)
class ViewCheck:
    verdict: str  # same / moved / different / unsure
    ref_points: int
    cur_points: int
    inliers: int
    shift: float | None = None  # fraction of the image size
    turn: float | None = None  # degrees
    zoom: float | None = None
    # the movement, reference -> current, in image fractions: x' = a x + b y + c,
    # y' = d x + e y + f  (a, b, c, d, e, f); only for "same" and "moved"
    matrix: tuple[float, float, float, float, float, float] | None = None

    def apply(self, x: float, y: float) -> tuple[float, float]:
        """A point of the reference view, where it is now."""
        assert self.matrix is not None
        a, b, c, d, e, f = self.matrix
        return (a * x + b * y + c, d * x + e * y + f)

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict, "ref_points": self.ref_points,
            "cur_points": self.cur_points, "inliers": self.inliers,
            "shift": None if self.shift is None else round(self.shift, 3),
            "turn": None if self.turn is None else round(self.turn, 1),
            "zoom": None if self.zoom is None else round(self.zoom, 3),
        }  # fmt: skip


def prepare(image: Image, people: Sequence[Detection]) -> tuple[Gray, Gray]:
    """Grey picture at a fixed width and a mask of the background (people removed)."""
    scale = WORK_WIDTH / image.shape[1]
    height = max(1, round(image.shape[0] * scale))
    small = cv2.resize(image, (WORK_WIDTH, height), interpolation=cv2.INTER_AREA)
    gray = np.asarray(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), dtype=np.uint8)
    mask = np.full(gray.shape, 255, dtype=np.uint8)
    for p in people:
        b = p.box
        x1, y1, x2, y2 = b.x1 * scale, b.y1 * scale, b.x2 * scale, b.y2 * scale
        pw, ph = (x2 - x1) * 0.15, (y2 - y1) * 0.1
        mask[max(0, int(y1 - ph)) : int(y2 + ph) + 1, max(0, int(x1 - pw)) : int(x2 + pw) + 1] = 0
    return gray, mask


class ViewMonitor:
    def __init__(
        self,
        *,
        confirm: int = 3,
        min_inliers: int = 30,
        max_shift: float = 0.04,
        max_turn: float = 4.0,
        max_zoom: float = 0.1,
        rich: int = 200,
        min_points: int = 60,
        min_detail: float = 4.0,
    ) -> None:
        self.confirm, self.min_inliers = confirm, min_inliers
        self.max_shift, self.max_turn, self.max_zoom = max_shift, max_turn, max_zoom
        self.rich, self.min_points = rich, min_points
        self.min_detail = min_detail  # grey-level spread below which a frame is blank
        self._orb = cv2.ORB.create(nfeatures=800, fastThreshold=10)
        self._matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
        self._ref: tuple[Gray, Gray] | None = None
        self._ref_features: tuple[Any, Any] | None = None
        self._strikes = 0
        self.last: ViewCheck | None = None
        self.change: ViewCheck | None = None  # the check behind the last change

    @property
    def has_reference(self) -> bool:
        return self._ref is not None

    def observe(self, image: Image, people: Sequence[Detection]) -> bool:
        """One check; True when the view has changed (the new view becomes the
        reference)."""
        gray, mask = prepare(image, people)
        if float(gray.std()) < self.min_detail:
            return False  # black or blank (a dropped stream): never a reference, no verdict
        if self._ref is None or self._ref[0].shape != gray.shape:
            changed = self._ref is not None  # a new resolution is a new view
            self._set_reference(gray, mask)
            self.change = None
            return changed
        check = self.compare(gray, mask)
        self.last = check
        if check.verdict in ("moved", "different"):
            self._strikes += 1
        elif check.verdict == "same":
            self._strikes = 0
        if self._strikes < self.confirm:
            return False
        self._set_reference(gray, mask)
        self.change = check
        return True

    def compare(self, gray: Gray, mask: Gray) -> ViewCheck:
        assert self._ref_features is not None
        k1, d1 = self._ref_features
        k2, d2 = self._orb.detectAndCompute(gray, mask)
        n1, n2 = len(k1), len(k2)
        if d1 is None or d2 is None or n1 < self.min_points or n2 < self.min_points:
            return ViewCheck("unsure", n1, n2, 0)
        pairs = self._matcher.knnMatch(d1, d2, k=2)
        good = [m for m, n in (p for p in pairs if len(p) == 2) if m.distance < 0.8 * n.distance]
        inliers, matrix = 0, None
        if len(good) >= 3:
            src = np.array([k1[m.queryIdx].pt for m in good], dtype=np.float32)
            dst = np.array([k2[m.trainIdx].pt for m in good], dtype=np.float32)
            matrix, mask_in = cv2.estimateAffinePartial2D(
                src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0
            )
            inliers = int(mask_in.sum()) if mask_in is not None else 0
        if matrix is None or inliers < self.min_inliers:
            few = inliers < self.min_inliers // 3
            verdict = "different" if few and n1 >= self.rich and n2 >= self.rich else "unsure"
            return ViewCheck(verdict, n1, n2, inliers)
        h, w = gray.shape
        shift = max(abs(float(matrix[0, 2])) / w, abs(float(matrix[1, 2])) / h)
        turn = math.degrees(math.atan2(float(matrix[1, 0]), float(matrix[0, 0])))
        zoom = math.hypot(float(matrix[0, 0]), float(matrix[1, 0]))
        moved = shift > self.max_shift or abs(turn) > self.max_turn or abs(zoom - 1) > self.max_zoom
        m = [float(v) for v in matrix.ravel()]
        normalised = (m[0], m[1] * h / w, m[2] / w, m[3] * w / h, m[4], m[5] / h)
        verdict = "moved" if moved else "same"
        return ViewCheck(verdict, n1, n2, inliers, shift, turn, zoom, normalised)

    def _set_reference(self, gray: Gray, mask: Gray) -> None:
        self._ref = (gray, mask)
        self._ref_features = self._orb.detectAndCompute(gray, mask)
        self._strikes = 0

    # persistence: the view a learned layout belongs to survives restarts
    def snapshot(self) -> dict[str, Any] | None:
        if self._ref is None:
            return None
        gray, mask = self._ref
        ok, png = cv2.imencode(".png", gray)
        if not ok:
            return None
        return {
            "shape": list(gray.shape),
            "gray": base64.b64encode(png.tobytes()).decode(),
            "mask": base64.b64encode(np.packbits(mask > 0).tobytes()).decode(),
        }

    def restore(self, data: dict[str, Any] | None) -> None:
        if not data or "gray" not in data:
            return  # nothing stored, or the first version's format: start afresh
        h, w = (int(v) for v in data["shape"])
        raw = np.frombuffer(base64.b64decode(data["gray"]), dtype=np.uint8)
        gray = cv2.imdecode(raw, cv2.IMREAD_GRAYSCALE)
        bits = np.unpackbits(np.frombuffer(base64.b64decode(data["mask"]), dtype=np.uint8))
        if gray is None or gray.shape != (h, w):
            return
        mask = np.where(bits[: h * w].reshape(h, w), 255, 0).astype(np.uint8)
        self._set_reference(np.asarray(gray, dtype=np.uint8), mask)
