"""Frame annotation: person boxes, confidences, pose skeletons, status header."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import cv2

from restaurant_ai.analytics.capacity import CapacityReadout, CapacityStatus
from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter
from restaurant_ai.camera.types import Image
from restaurant_ai.detection.types import CocoKeypoint as K
from restaurant_ai.detection.types import Detection

Color = tuple[int, int, int]  # BGR

SKELETON: tuple[tuple[K, K], ...] = (
    (K.LEFT_SHOULDER, K.RIGHT_SHOULDER),
    (K.LEFT_SHOULDER, K.LEFT_ELBOW),
    (K.LEFT_ELBOW, K.LEFT_WRIST),
    (K.RIGHT_SHOULDER, K.RIGHT_ELBOW),
    (K.RIGHT_ELBOW, K.RIGHT_WRIST),
    (K.LEFT_SHOULDER, K.LEFT_HIP),
    (K.RIGHT_SHOULDER, K.RIGHT_HIP),
    (K.LEFT_HIP, K.RIGHT_HIP),
    (K.LEFT_HIP, K.LEFT_KNEE),
    (K.LEFT_KNEE, K.LEFT_ANKLE),
    (K.RIGHT_HIP, K.RIGHT_KNEE),
    (K.RIGHT_KNEE, K.RIGHT_ANKLE),
)


@dataclass(frozen=True)
class AnnotationStyle:
    box_color: Color = (60, 200, 60)
    skeleton_color: Color = (255, 170, 0)
    keypoint_color: Color = (40, 40, 230)
    header_bg: Color = (20, 20, 20)
    header_fg: Color = (255, 255, 255)
    keypoint_min_conf: float = 0.5
    draw_skeleton: bool = True
    draw_confidence: bool = True

    @staticmethod
    def scale_for(image: Image) -> float:
        """Line/text scale relative to a 1080p frame, so 720p and 4K look alike."""
        return max(0.5, float(image.shape[0]) / 1080)


def draw_people(
    image: Image,
    people: Sequence[Detection],
    style: AnnotationStyle,
    labels: Sequence[str] | None = None,
) -> None:
    """Draw boxes, labels and skeletons **in place**.

    The label above each box is ``labels[i]`` when given (e.g. a track id),
    otherwise the confidence (if ``style.draw_confidence``).
    """
    if labels is not None and len(labels) != len(people):
        raise ValueError(f"{len(labels)} labels for {len(people)} people")
    s = AnnotationStyle.scale_for(image)
    thickness = max(1, round(3 * s))
    font_scale = 0.8 * s
    for i, person in enumerate(people):
        b = person.box
        cv2.rectangle(
            image, (int(b.x1), int(b.y1)), (int(b.x2), int(b.y2)), style.box_color, thickness
        )
        if labels is not None or style.draw_confidence:
            label = labels[i] if labels is not None else f"{person.confidence:.2f}"
            (tw, th), base = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness)
            y_top = max(0, int(b.y1) - th - base - 4)
            cv2.rectangle(
                image, (int(b.x1), y_top), (int(b.x1) + tw + 6, y_top + th + base + 4),
                style.box_color, -1,
            )  # fmt: skip
            cv2.putText(
                image, label, (int(b.x1) + 3, y_top + th + 2), cv2.FONT_HERSHEY_SIMPLEX,
                font_scale, (0, 0, 0), max(1, thickness - 1), cv2.LINE_AA,
            )  # fmt: skip
        kp = person.keypoints
        if style.draw_skeleton and kp is not None:
            visible = kp.confidence >= style.keypoint_min_conf
            for a, c in SKELETON:
                if visible[a] and visible[c]:
                    pa = (int(kp.xy[a][0]), int(kp.xy[a][1]))
                    pc = (int(kp.xy[c][0]), int(kp.xy[c][1]))
                    cv2.line(image, pa, pc, style.skeleton_color, thickness, cv2.LINE_AA)
            for i in range(len(kp.confidence)):
                if visible[i]:
                    center = (int(kp.xy[i][0]), int(kp.xy[i][1]))
                    cv2.circle(image, center, thickness + 2, style.keypoint_color, -1, cv2.LINE_AA)


def draw_header(image: Image, text: str, style: AnnotationStyle) -> None:
    """Status bar at the top-left, sized to its text (never clipped)."""
    s = AnnotationStyle.scale_for(image)
    font_scale = 1.0 * s
    thickness = max(1, round(2 * s))
    pad = round(12 * s)
    (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness)
    width = min(image.shape[1], tw + 2 * pad)
    cv2.rectangle(image, (0, 0), (width, th + base + 2 * pad), style.header_bg, -1)
    cv2.putText(
        image, text, (pad, pad + th), cv2.FONT_HERSHEY_SIMPLEX, font_scale,
        style.header_fg, thickness, cv2.LINE_AA,
    )  # fmt: skip


STATUS_COLORS: dict[CapacityStatus, Color] = {  # BGR badge backgrounds
    CapacityStatus.UNKNOWN: (90, 90, 90),
    CapacityStatus.AVAILABLE: (60, 140, 40),
    CapacityStatus.NEAR_FULL: (0, 140, 230),
    CapacityStatus.FULL: (0, 90, 220),
    CapacityStatus.OVER_CAPACITY: (30, 30, 200),
}


def capacity_lines(readout: CapacityReadout) -> tuple[str, str]:
    """Two-line text of the capacity badge."""
    if readout.capacity is None or readout.percent is None:
        return f"Occupancy: {readout.count}", "Capacity not configured"
    first = f"Occupancy: {readout.count} / {readout.capacity} ({readout.percent:.0f}%)"
    if readout.status is CapacityStatus.OVER_CAPACITY:
        return first, f"OVER CAPACITY by {readout.over_by}"
    return first, f"Available: {readout.available}"


def draw_capacity(image: Image, readout: CapacityReadout, style: AnnotationStyle) -> None:
    """Capacity badge at the top-right, coloured by status, **in place** (never clipped)."""
    s = AnnotationStyle.scale_for(image)
    font_scale = 1.0 * s
    thickness = max(1, round(2 * s))
    pad = round(12 * s)
    lines = capacity_lines(readout)
    sizes = [cv2.getTextSize(t, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness) for t in lines]
    line_h = max(th + base for (_, th), base in sizes) + pad // 2
    width = min(image.shape[1], max(tw for (tw, _), _ in sizes) + 2 * pad)
    x0 = image.shape[1] - width
    height = min(image.shape[0], len(lines) * line_h + pad)
    cv2.rectangle(image, (x0, 0), (image.shape[1], height), STATUS_COLORS[readout.status], -1)
    for i, ((_, th), _) in enumerate(sizes):
        cv2.putText(
            image, lines[i], (x0 + pad, pad + th + i * line_h), cv2.FONT_HERSHEY_SIMPLEX,
            font_scale, style.header_fg, thickness, cv2.LINE_AA,
        )  # fmt: skip


_POSE_ONLY_PRIVACY = PrivacyFilter(BlurMethod.PIXELATE)


def annotate(
    image: Image,
    people: Sequence[Detection],
    header: str | None = None,
    *,
    style: AnnotationStyle | None = None,
    privacy: PrivacyFilter | None = _POSE_ONLY_PRIVACY,
    anonymise: Sequence[Detection] | None = None,
    capacity: CapacityReadout | None = None,
    labels: Sequence[str] | None = None,
) -> Image:
    """Return an annotated **copy** of ``image`` (the input is never modified).

    Faces are anonymised before anything is drawn. The default filter uses pose
    head regions only; pass a ``PrivacyFilter`` with a face detector for published
    output. ``privacy=None`` disables anonymisation — internal debugging only.
    ``anonymise`` lists whose faces to hide (default: ``people``); pass
    ``DetectionResult.people_to_anonymise`` to include low-confidence candidates.
    ``labels`` (one per person, e.g. track ids) replace the confidence labels.
    """
    style = style or AnnotationStyle()
    out = image.copy()
    if privacy is not None:
        privacy.apply(out, people if anonymise is None else anonymise)
    draw_people(out, people, style, labels)
    if header:
        draw_header(out, header, style)
    if capacity is not None:
        draw_capacity(out, capacity, style)
    return out
