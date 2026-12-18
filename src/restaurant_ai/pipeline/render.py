"""Annotated frame for video files and the live stream (Modules 1.4-2.9, 3.2).

One renderer for the CLI's video and the service's frame buffer, so both show the
same overlays. Faces are anonymised before anything else is drawn, so an overlay can
never un-blur a face.
"""

from __future__ import annotations

import cv2
import numpy as np

from restaurant_ai.annotation import annotate
from restaurant_ai.annotation.layout_overlay import draw_layout
from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.camera.types import Image
from restaurant_ai.detection.types import BoundingBox, Detection, Keypoints
from restaurant_ai.occupancy.pipeline import PersonState
from restaurant_ai.occupancy.staff_filter import Exclusion
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.pipeline.engine import FrameOutput
from restaurant_ai.plates import PlateState, PlateView
from restaurant_ai.posture import Posture
from restaurant_ai.table_mapping.model import CameraLayout

OCCUPIED_SEAT = (0, 0, 230)  # BGR red
STATE_COLORS = {  # BGR, table outline per state (Module 2.7)
    TableState.EMPTY: (60, 200, 60),
    TableState.OCCUPIED: (0, 0, 230),
    TableState.AWAY: (0, 160, 255),
    TableState.NEEDS_CLEANING: (200, 60, 200),
    TableState.UNKNOWN: (160, 160, 160),
    TableState.NEEDS_VERIFICATION: (0, 230, 255),
}
PLATE_COLORS = {  # BGR (Module 4.2)
    PlateState.HAS_FOOD: (60, 200, 60),
    PlateState.EMPTY: (0, 140, 255),
    PlateState.UNKNOWN: (200, 200, 200),
}
PLATE_TEXT = {PlateState.HAS_FOOD: "food", PlateState.EMPTY: "empty", PlateState.UNKNOWN: "?"}
POSTURE_TEXT = {Posture.SITTING: "sit", Posture.STANDING: "stand", Posture.UNKNOWN: "?"}
ZONE_TEXT = {
    Exclusion.STAFF: "staff",
    Exclusion.STAFF_ZONE: "staff",
    Exclusion.WALKWAY: "walkway",
    Exclusion.IGNORE_ZONE: "ignore",
}


def scale_detection(det: Detection, scale: float) -> Detection:
    """The same detection on a picture resized by ``scale``."""
    b = det.box
    kp = det.keypoints
    return Detection(
        det.class_id,
        det.class_name,
        det.confidence,
        BoundingBox(b.x1 * scale, b.y1 * scale, b.x2 * scale, b.y2 * scale),
        None if kp is None else Keypoints((kp.xy * scale).astype(np.float32), kp.confidence),
    )


def table_label(
    table_id: str, state: TableState, locked: int | None, seen: int, items: bool | None = None
) -> str:
    """ "T1 occupied 2", plus "(seen n)" when the raw count differs from the locked one and
    "items" when items are left on the tabletop (Module 2.9)."""
    count = "?" if locked is None else str(locked)
    extra = f" (seen {seen})" if locked is not None and seen != locked else ""
    return f"{table_id} {state.value} {count}{extra}" + (" items" if items else "")


def person_labels(states: list[PersonState]) -> list[str]:
    """ "#id <posture>" (+ " S <s>" while stationary, "@<seat>" when seated at a seat,
    "@-" when seated elsewhere, "[staff]" etc. when excluded by a zone or as staff);
    "-" for people not tracked yet."""
    labels = []
    for st in states:
        if st.track is None:
            labels.append("-")
            continue
        text = f"#{st.track.track_id} {POSTURE_TEXT[st.posture_value]}"
        if st.track.is_stationary:
            text += f" S {st.track.stationary_seconds:.0f}s"
        zone = next(
            (
                ZONE_TEXT[e]
                for e in (st.candidate.exclusions if st.candidate else ())
                if e in ZONE_TEXT
            ),
            None,
        )
        if st.seat is not None:
            text += f" @{st.seat.seat_id}" + ("?" if st.seat.ambiguous else "")
        elif st.seated:
            text += " @-"  # seated, but not at a mapped seat
        labels.append(text + (f" [{zone}]" if zone else ""))
    return labels


def draw_plates(image: Image, plates: tuple[PlateView, ...]) -> None:
    """Each plate outlined in its state's colour with "food", "empty" or "?"; a plate not
    seen at the last check (covered, or missed) is drawn thin and marked "hidden".
    In place, after anonymisation."""
    height, width = image.shape[:2]
    for plate in plates:
        x1, y1, x2, y2 = plate.box
        p1 = (int(x1 * width), int(y1 * height))
        p2 = (int(x2 * width), int(y2 * height))
        color = PLATE_COLORS[plate.state]
        cv2.rectangle(image, p1, p2, color, 2 if plate.visible else 1, cv2.LINE_AA)
        text = PLATE_TEXT[plate.state] + ("" if plate.visible else " hidden")
        cv2.putText(
            image, text, (p1[0], max(10, p1[1] - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, color, 1,
            cv2.LINE_AA,
        )  # fmt: skip


def render_frame(
    out: FrameOutput,
    header: str,
    *,
    privacy: PrivacyFilter | None,
    layout: CameraLayout | None = None,
    max_width: int | None = None,
) -> Image:
    """The annotated image of one processed frame (``layout``: draw tables and seats).

    ``max_width``: shrink a wider frame **first**, then anonymise and draw at that size
    (Module 4.1): the picture that leaves is the same size either way, at a fraction of
    the cost. Faces are found on the shrunk picture, i.e. on exactly what is shown."""
    image = out.frame.image
    people, anonymise = list(out.people), out.detection.people_to_anonymise
    width = image.shape[1]
    if max_width is not None and width > max_width:
        scale = max_width / width
        image = np.asarray(
            cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA),
            dtype=np.uint8,
        )
        people = [scale_detection(p, scale) for p in people]
        anonymise = tuple(scale_detection(p, scale) for p in anonymise)
    image = annotate(
        image,
        people,
        header,
        privacy=privacy,
        anonymise=anonymise,
        capacity=out.readout,
        labels=person_labels(out.persons),
    )
    if layout is not None:
        association = out.association
        occupied = (
            {a.seat_id: OCCUPIED_SEAT for a in association.assignments} if association else {}
        )
        draw_layout(  # after anonymisation: never un-blurs faces
            image,
            layout,
            seat_colors=occupied,
            table_colors={t.table_id: STATE_COLORS[t.state] for t in out.tables},
            table_text={
                t.table_id: table_label(t.table_id, t.state, t.locked, t.seated, t.items)
                for t in out.tables
            },
        )
        draw_plates(image, out.plates)
    return image
