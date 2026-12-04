"""Person tracking, motion and dwell (Module 2.3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.annotation.draw import AnnotationStyle, draw_people
from restaurant_ai.detection.types import NUM_KEYPOINTS, BoundingBox, Detection, Keypoints
from restaurant_ai.tracking import (
    CameraMotion,
    MotionEstimator,
    PeopleTracking,
    PersonTracker,
    TrackedDetection,
    TrackerType,
    TrackingConfig,
    load_tracking_config,
    relative_shift,
    shift,
)

T0 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
CONFIG = TrackingConfig()


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def body(
    cx: float, top: float, height: float, *, visible: tuple[int, ...] | None = None
) -> Keypoints:
    """Upright skeleton; ``visible`` restricts which keypoints are confident."""
    xy = np.stack(
        [np.full(NUM_KEYPOINTS, cx), top + np.linspace(0.05, 0.95, NUM_KEYPOINTS) * height], axis=1
    ).astype(np.float32)
    conf = np.full(NUM_KEYPOINTS, 0.9, np.float32)
    if visible is not None:
        conf[:] = 0.1
        conf[list(visible)] = 0.9
    return Keypoints(xy=xy, confidence=conf)


def person(cx: float, top: float = 100, height: float = 300, conf: float = 0.9,
           kp: Keypoints | None = None) -> Detection:  # fmt: skip
    box = BoundingBox(cx - height / 4, top, cx + height / 4, top + height)
    return Detection(0, "person", conf, box, kp if kp is not None else body(cx, top, height))


def moved(det: Detection, dx: float = 0, dy: float = 0, *, arms_dx: float = 0) -> Detection:
    """Same person moved by (dx, dy); ``arms_dx`` additionally moves elbows and wrists."""
    assert det.keypoints is not None
    xy = det.keypoints.xy.copy()
    xy[:, 0] += dx
    xy[:, 1] += dy
    xy[[7, 8, 9, 10], 0] += arms_dx
    b = det.box
    box = BoundingBox(b.x1 + dx, b.y1 + dy, b.x2 + dx, b.y2 + dy)
    return Detection(0, "person", det.confidence, box, Keypoints(xy, det.keypoints.confidence))


# ------------------------------------------------------------------ config


class TestConfig:
    def test_repository_config(self) -> None:
        cfg = load_tracking_config()
        assert cfg.tracker is TrackerType.BYTETRACK and not cfg.compensate_camera_motion

    def test_lost_seconds_become_frames(self) -> None:
        cfg = TrackingConfig(lost_seconds=4.0)
        assert cfg.lost_frames(3.0) == 12 and cfg.lost_frames(30.0) == 120
        assert TrackingConfig(lost_seconds=0.1).lost_frames(1.0) == 1
        with pytest.raises(ValueError, match="fps"):
            cfg.lost_frames(0)

    def test_validation(self) -> None:
        with pytest.raises(ValidationError):
            TrackingConfig.model_validate({"stationary_radius": 0})
        with pytest.raises(ValidationError):
            TrackingConfig.model_validate({"tracker": "deepsort"})


# ------------------------------------------------------------------ tracker


class TestPersonTracker:
    @pytest.mark.parametrize("tracker", list(TrackerType))
    def test_two_people_keep_their_ids(self, tracker: TrackerType) -> None:
        t = PersonTracker(TrackingConfig(tracker=tracker), fps=3)
        ids = []
        for k in range(10):
            frame = [person(200 + 5 * k), person(700 - 5 * k)]
            ids.append([x.track_id for x in t.update(frame)])
        assert ids[0] == [1, 2] and all(i == [1, 2] for i in ids)

    def test_output_keeps_original_detection_in_input_order(self) -> None:
        t = PersonTracker(CONFIG, fps=3)
        a, b = person(700), person(200)
        out = t.update([a, b])
        assert [x.detection for x in out] == [a, b]  # identity, not the Kalman box

    def test_short_gap_keeps_id_long_gap_does_not(self) -> None:
        t = PersonTracker(TrackingConfig(lost_seconds=2.0), fps=3)  # 6 frames
        for _ in range(3):
            t.update([person(300)])
        for _ in range(5):  # hidden for 5 frames (< 2 s)
            t.update([])
        assert [x.track_id for x in t.update([person(300)])] == [1]
        for _ in range(8):  # hidden longer than 2 s
            t.update([])
        t.update([person(300)])
        assert [x.track_id for x in t.update([person(300)])] == [2]

    def test_new_person_needs_confirmation_and_reset_restarts_ids(self) -> None:
        t = PersonTracker(CONFIG, fps=3)
        t.update([person(200)])
        assert [x.track_id for x in t.update([person(200), person(800)])] == [1]  # unconfirmed
        assert [x.track_id for x in t.update([person(200), person(800)])] == [1, 2]
        t.reset()
        assert [x.track_id for x in t.update([person(500)])] == [1]

    def test_empty_frames(self) -> None:
        assert PersonTracker(CONFIG, fps=3).update([]) == []


# ------------------------------------------------------------------ movement


class TestShift:
    def test_torso_first_ignores_arms(self) -> None:
        a = person(300)
        b = moved(a, arms_dx=80)  # only elbows/wrists move
        assert shift(a, b) == (0.0, 0.0)
        assert relative_shift(a, moved(a, dx=30), CONFIG) == pytest.approx(0.1)

    def test_falls_back_to_all_keypoints_then_box(self) -> None:
        no_torso = body(300, 100, 300, visible=(0, 1, 2, 3, 9))  # head and a wrist
        a = person(300, kp=no_torso)
        b = moved(a, dx=12, arms_dx=50)
        assert shift(a, b) == pytest.approx((12.0, 0.0))  # median of 5 points
        blind = body(300, 100, 300, visible=())
        c = person(300, kp=blind)
        assert shift(c, moved(c, dx=7, dy=3)) == pytest.approx((7.0, 3.0))  # box centre

    def test_camera_offset_is_subtracted(self) -> None:
        a = person(300)
        b = moved(a, dx=40)  # all of it camera motion
        assert relative_shift(a, b, CONFIG, offsets=((0, 0), (40, 0))) == pytest.approx(0)


# ------------------------------------------------------------------ dwell


def run_motion(
    frames: list[tuple[float, Detection]], config: TrackingConfig = CONFIG
) -> list[tuple[bool, float, float | None]]:
    est = MotionEstimator(config)
    out = []
    for ts, det in frames:
        (track,) = est.update(at(ts), [TrackedDetection(1, det)])
        out.append((track.is_stationary, track.stationary_seconds, track.speed))
    return out


class TestMotionEstimator:
    def test_still_person_becomes_stationary_after_window(self) -> None:
        p = person(300)
        out = run_motion([(k / 3, p) for k in range(10)])  # 3 FPS, 3 s
        assert [s for s, _, _ in out[:6]] == [False] * 6
        assert out[6][0] and out[6][1] == pytest.approx(2.0)
        assert out[9][1] == pytest.approx(3.0)  # dwell counts from the start of the period
        assert out[9][2] == pytest.approx(0.0)

    def test_gestures_and_leaning_do_not_reset_dwell(self) -> None:
        p = person(300)
        frames = [(k / 3, moved(p, dx=(45 if k % 2 else 0), arms_dx=60)) for k in range(12)]
        out = run_motion(frames)  # leaning 0.15 box heights back and forth
        assert all(s for s, _, _ in out[6:])

    def test_walking_is_never_stationary_and_has_speed(self) -> None:
        p = person(300)
        out = run_motion([(k / 3, moved(p, dx=100 * k)) for k in range(12)])  # 1 h/s
        assert not any(s for s, _, _ in out)
        assert out[5][2] == pytest.approx(1.0)

    def test_sitting_down_starts_a_new_period(self) -> None:
        p = person(300)
        frames = [(k / 3, moved(p, dx=100 * k)) for k in range(4)]  # walking in
        frames += [(k / 3, moved(p, dx=300)) for k in range(4, 14)]  # sits at x+300
        out = run_motion(frames)
        assert not out[8][0] and out[9][0]  # arrived at k=3 (t=1 s), settled 2 s later
        assert out[13][1] == pytest.approx(13 / 3 - 1)  # dwell counts from arrival

    def test_place_since_is_known_before_settling(self) -> None:
        est = MotionEstimator(CONFIG)
        p = person(300)
        tracks = []
        for k in range(8):  # walks for 1 s, then stays at x+300
            det = moved(p, dx=100 * min(k, 3))
            tracks += est.update(at(k / 3), [TrackedDetection(1, det)])
        assert tracks[1].place_since == at(1 / 3)  # each step is a new place while walking
        assert tracks[5].place_since == at(1.0) and not tracks[5].is_stationary
        assert tracks[7].place_since == at(1.0)

    def test_short_gap_keeps_dwell(self) -> None:
        p = person(300)
        out = run_motion([(t, p) for t in (0, 1, 2, 3.5, 4)])  # missing 2-3.5 s
        assert out[-1][0] and out[-1][1] == pytest.approx(4.0)

    def test_camera_motion_compensated(self) -> None:
        p = person(300)
        est = MotionEstimator(CONFIG)
        tracks = []
        for k in range(10):  # camera pans 30 px per frame, person sits still in the scene
            det = moved(p, dx=30 * k)
            tracks += est.update(at(k / 3), [TrackedDetection(1, det)], camera_offset=(30 * k, 0))
        assert tracks[-1].is_stationary and tracks[-1].speed == pytest.approx(0)

    def test_time_going_backwards_resets(self) -> None:
        est = MotionEstimator(CONFIG)
        p = person(300)
        for k in range(8):
            est.update(at(k / 3), [TrackedDetection(1, p)])
        (track,) = est.update(at(0), [TrackedDetection(1, p)])
        assert not track.is_stationary and track.age_seconds == 0


# ------------------------------------------------------------------ camera motion, pipeline


def scene(dx: int, dy: int) -> np.ndarray:
    rng = np.random.default_rng(1)
    base = cv2.GaussianBlur((rng.random((420, 760)) * 255).astype(np.uint8), (7, 7), 0)
    m = np.float32([[1, 0, dx], [0, 1, dy]])
    shifted = cv2.warpAffine(base, m, (760, 420), borderMode=cv2.BORDER_REFLECT)
    return cv2.cvtColor(shifted[30:390, 40:680], cv2.COLOR_GRAY2BGR)


def test_camera_motion_recovers_translation() -> None:
    cam = CameraMotion(work_width=320)
    assert cam.update(scene(0, 0)) == (0.0, 0.0)
    ox, oy = cam.update(scene(16, -8))
    assert ox == pytest.approx(16, abs=1.5) and oy == pytest.approx(-8, abs=1.5)
    cam.reset()
    assert cam.offset == (0.0, 0.0)


def test_pipeline_end_to_end() -> None:
    pipeline = PeopleTracking(CONFIG.model_copy(update={"compensate_camera_motion": True}), fps=3)
    tracks = ()
    for k in range(9):
        tracks = pipeline.update(at(k / 3), [person(300), person(800 + 40 * k)], image=scene(0, 0))
    assert [t.track_id for t in tracks] == [1, 2]
    assert tracks[0].is_stationary and not tracks[1].is_stationary
    pipeline.reset()
    assert pipeline.update(at(0), [person(300)])[0].track_id == 1


def test_draw_people_labels() -> None:
    image = np.zeros((480, 640, 3), np.uint8)
    draw_people(image, [person(300)], AnnotationStyle(), labels=["#7 S 12s"])
    assert image.any()
    with pytest.raises(ValueError, match="labels"):
        draw_people(image, [person(300)], AnnotationStyle(), labels=[])
