"""Annotated frame for video files and the live stream (Modules 1.4-2.9, 3.2).

One renderer for the CLI's video and the service's frame buffer, so both show the
same overlays. Faces are anonymised before anything else is drawn, so an overlay can
never un-blur a face.
"""

from __future__ import annotations

from restaurant_ai.annotation import annotate
from restaurant_ai.annotation.layout_overlay import draw_layout
from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.camera.types import Image
from restaurant_ai.occupancy.pipeline import PersonState
from restaurant_ai.occupancy.staff_filter import Exclusion
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.pipeline.engine import FrameOutput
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
POSTURE_TEXT = {Posture.SITTING: "sit", Posture.STANDING: "stand", Posture.UNKNOWN: "?"}
ZONE_TEXT = {
    Exclusion.STAFF: "staff",
    Exclusion.STAFF_ZONE: "staff",
    Exclusion.WALKWAY: "walkway",
    Exclusion.IGNORE_ZONE: "ignore",
}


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


def render_frame(
    out: FrameOutput,
    header: str,
    *,
    privacy: PrivacyFilter | None,
    layout: CameraLayout | None = None,
) -> Image:
    """The annotated image of one processed frame (``layout``: draw tables and seats)."""
    image = annotate(
        out.frame.image,
        list(out.people),
        header,
        privacy=privacy,
        anonymise=out.detection.people_to_anonymise,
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
    return image
