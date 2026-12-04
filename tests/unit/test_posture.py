"""Sitting / standing classification (Module 2.4)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.detection.types import NUM_KEYPOINTS, BoundingBox, Detection, Keypoints
from restaurant_ai.detection.types import CocoKeypoint as K
from restaurant_ai.evaluation.ground_truth import (
    PostureLabel,
    PostureLabels,
    load_posture_labels,
)
from restaurant_ai.evaluation.labelling import FrameReader, PostureStore
from restaurant_ai.evaluation.posture_scoring import PostureConfusion
from restaurant_ai.posture import (
    Evidence,
    Posture,
    PostureConfig,
    PostureSmoother,
    PostureThresholds,
    classify,
    load_posture_config,
    pose_features,
)
from restaurant_ai.table_mapping import SeatType

T0 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
TH = PostureThresholds()


def skeleton(points: dict[K, tuple[float, float]]) -> Detection:
    """Person with only ``points`` visible (both sides at the same place)."""
    xy = np.zeros((NUM_KEYPOINTS, 2), np.float32)
    conf = np.zeros(NUM_KEYPOINTS, np.float32)
    for k, p in points.items():
        xy[k] = p
        conf[k] = 0.9
    pts = np.array(list(points.values()))
    box = BoundingBox(pts[:, 0].min() - 20, pts[:, 1].min() - 30, pts[:, 0].max() + 20,
                      pts[:, 1].max() + 10)  # fmt: skip
    return Detection(0, "person", 0.9, box, Keypoints(xy, conf))


Point = tuple[float, float]


def body(
    hip: Point, knee: Point | None, ankle: Point | None, shoulder: Point = (100, 100)
) -> Detection:
    pts = {K.LEFT_SHOULDER: shoulder, K.RIGHT_SHOULDER: shoulder, K.LEFT_HIP: hip, K.RIGHT_HIP: hip}
    if knee:
        pts |= {K.LEFT_KNEE: knee, K.RIGHT_KNEE: knee}
    if ankle:
        pts |= {K.LEFT_ANKLE: ankle, K.RIGHT_ANKLE: ankle}
    return skeleton(pts)


STANDING = body(hip=(100, 200), knee=(100, 290), ankle=(100, 380))
SITTING_SIDE = body(hip=(100, 200), knee=(185, 205), ankle=(185, 290))
SITTING_FRONT = body(hip=(100, 200), knee=(140, 230), ankle=None)  # thigh towards camera
BENDING_OVER = body(hip=(100, 200), knee=(100, 290), ankle=(100, 380), shoulder=(190, 150))
LEGS_HIDDEN = body(hip=(100, 200), knee=None, ankle=None)


class TestFeatures:
    def test_standing_and_sitting_geometry(self) -> None:
        s = pose_features(STANDING)
        assert s.bend == pytest.approx(0) and s.knee_angle == pytest.approx(180)
        assert s.thigh_ratio == pytest.approx(0.9) and s.legs_visible
        sit = pose_features(SITTING_SIDE)
        assert sit.bend == pytest.approx(86.6, abs=0.5)
        assert sit.knee_angle == pytest.approx(93.4, abs=0.5)

    def test_hidden_legs_and_missing_keypoints(self) -> None:
        f = pose_features(LEGS_HIDDEN)
        assert not f.legs_visible and f.bend is None and f.knee_angle is None
        no_kp = Detection(0, "person", 0.9, BoundingBox(0, 0, 50, 150))
        g = pose_features(no_kp)
        assert g.aspect == pytest.approx(3.0) and g.bend is None
        assert pose_features(STANDING).as_dict()["legs_visible"] is True


class TestRules:
    @pytest.mark.parametrize(
        ("det", "expected", "reason"),
        [
            (STANDING, Posture.STANDING, "thigh in line with torso"),
            (SITTING_SIDE, Posture.SITTING, "thigh bent from torso"),
            (SITTING_FRONT, Posture.SITTING, "thigh bent from torso"),
            (BENDING_OVER, Posture.UNKNOWN, "bent at the hip, knee straight"),
            (LEGS_HIDDEN, Posture.UNKNOWN, "legs not visible"),
        ],
    )
    def test_single_frame(self, det: Detection, expected: Posture, reason: str) -> None:
        estimate = classify(det, TH)
        assert estimate.posture is expected and estimate.reason == reason
        assert (estimate.confidence > 0) == (expected is not Posture.UNKNOWN)

    def test_ambiguous_bend_and_contradicting_knee(self) -> None:
        half = body(hip=(100, 200), knee=(155, 280), ankle=None)  # bend about 35
        assert classify(half, TH).reason == "ambiguous bend"
        kneeling = body(hip=(100, 200), knee=(100, 290), ankle=(10, 290))  # knee 90
        assert classify(kneeling, TH).reason == "thigh straight but knee bent"

    def test_knee_only_when_torso_missing(self) -> None:
        legs = skeleton({K.LEFT_HIP: (100, 200), K.LEFT_KNEE: (100, 290), K.LEFT_ANKLE: (100, 380)})
        assert classify(legs, TH).posture is Posture.STANDING

    def test_motion(self) -> None:
        walking = classify(LEGS_HIDDEN, TH, speed=0.9)
        assert walking.posture is Posture.STANDING and walking.reason == "walking"
        assert classify(LEGS_HIDDEN, TH, speed=0.2).posture is Posture.UNKNOWN
        assert classify(SITTING_SIDE, TH, speed=0.9).reason == "legs sitting but moving"

    def test_high_seat_and_motion_switch(self) -> None:
        on_stool = classify(STANDING, TH, seat_type=SeatType.STOOL)
        assert (
            on_stool.posture is Posture.UNKNOWN
            and on_stool.reason == "thigh straight on a high seat"
        )
        assert classify(SITTING_SIDE, TH, seat_type=SeatType.STOOL).posture is Posture.SITTING
        assert classify(STANDING, TH, seat_type=SeatType.CHAIR).posture is Posture.STANDING
        no_motion = PostureThresholds(use_motion=False)
        assert classify(LEGS_HIDDEN, no_motion, speed=2.0).posture is Posture.UNKNOWN
        assert classify(SITTING_SIDE, TH).evidence is Evidence.LEGS
        assert classify(LEGS_HIDDEN, TH).evidence is Evidence.NONE

    def test_confidence_grows_with_margin(self) -> None:
        clear = classify(SITTING_SIDE, TH).confidence
        borderline = classify(body((100, 200), (150, 250), None), TH).confidence  # bend 45
        assert borderline == pytest.approx(0.6) and clear > borderline

    def test_config(self) -> None:
        cfg = load_posture_config()
        assert cfg.for_camera("anything") == cfg.default
        custom = PostureConfig(per_camera={"cam09": PostureThresholds(sitting_min_bend=60)})
        assert custom.for_camera("cam09").sitting_min_bend == 60
        with pytest.raises(ValidationError):
            PostureThresholds(standing_max_bend=50, sitting_min_bend=40)
        with pytest.raises(ValidationError):
            PostureThresholds(bent_knee=170, straight_knee=160)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


class TestSmoother:
    def test_decision_survives_hidden_legs_until_memory_ends(self) -> None:
        smoother = PostureSmoother(memory_seconds=10)
        sit, hidden = classify(SITTING_SIDE, TH), classify(LEGS_HIDDEN, TH)
        first = smoother.update(1, at(0), sit)
        assert first.posture is Posture.SITTING and first.source == "current"
        filled = smoother.update(1, at(5), hidden)
        assert filled.posture is Posture.SITTING and filled.source == "memory"
        assert smoother.update(1, at(10.5), hidden).posture is Posture.UNKNOWN

    def test_current_evidence_wins_memory_votes_by_confidence(self) -> None:
        smoother = PostureSmoother(memory_seconds=10)
        sit, stand = classify(SITTING_SIDE, TH), classify(STANDING, TH)
        hidden = classify(LEGS_HIDDEN, TH)
        smoother.update(1, at(0), sit)
        smoother.update(1, at(1), sit)
        current = smoother.update(1, at(2), stand)
        assert current.posture is Posture.STANDING and current.votes == 3
        memory = smoother.update(1, at(3), hidden)  # 2 x 0.97 sitting vs 1.0 standing
        assert memory.posture is Posture.SITTING and memory.source == "memory"
        assert smoother.update(2, at(2), stand).posture is Posture.STANDING
        assert smoother.get(3).posture is Posture.UNKNOWN
        tie = PostureSmoother(10)
        tie.update(1, at(0), sit)
        flipped = type(sit)(Posture.STANDING, sit.confidence, "x", sit.features)
        tie.update(1, at(1), flipped)
        assert tie.update(1, at(2), hidden).posture is Posture.UNKNOWN

    def test_min_votes(self) -> None:
        smoother = PostureSmoother(10, min_votes=2)
        sit, hidden = classify(SITTING_SIDE, TH), classify(LEGS_HIDDEN, TH)
        smoother.update(1, at(0), sit)
        assert smoother.update(1, at(1), hidden).posture is Posture.UNKNOWN  # 1 vote only
        smoother.update(1, at(2), sit)
        assert smoother.update(1, at(3), hidden).posture is Posture.SITTING
        with pytest.raises(ValueError):
            PostureSmoother(10, min_votes=0)

    def test_walking_votes_expire_fast_and_votes_belong_to_a_place(self) -> None:
        smoother = PostureSmoother(10, motion_memory_seconds=2)
        walking, hidden = classify(LEGS_HIDDEN, TH, speed=1.0), classify(LEGS_HIDDEN, TH)
        assert walking.evidence is Evidence.MOTION
        smoother.update(1, at(0), walking)
        assert smoother.update(1, at(1.5), hidden).posture is Posture.STANDING
        assert smoother.update(1, at(3), hidden).posture is Posture.UNKNOWN  # sat down
        smoother.update(1, at(4), classify(STANDING, TH))
        moved = smoother.update(1, at(5), hidden, place_since=at(4.5))  # new place
        assert moved.posture is Posture.UNKNOWN

    def test_forget_and_time_backwards(self) -> None:
        smoother = PostureSmoother(10)
        smoother.update(1, at(5), classify(SITTING_SIDE, TH))
        smoother.forget({2})
        assert smoother.get(1).votes == 0
        smoother.update(1, at(5), classify(SITTING_SIDE, TH))
        smoother.update(2, at(1), classify(LEGS_HIDDEN, TH))  # replay restarted
        assert smoother.get(1).votes == 0
        with pytest.raises(ValueError):
            PostureSmoother(0)


def test_confusion_metrics() -> None:
    c = PostureConfusion()
    for truth, pred in [("sitting", "sitting")] * 6 + [("sitting", "unknown")] * 3 + [
        ("sitting", "standing"), ("standing", "standing"), ("standing", "standing"),
        ("standing", "unknown"), ("unknown", "sitting"),
    ]:  # fmt: skip
        c.add(truth, pred)
    assert c.accuracy("sitting") == 0.6 and c.accuracy("standing") == pytest.approx(0.667, 1e-3)
    assert c.unknown_rate() == pytest.approx(4 / 13, 1e-3) and c.contradictions == 1
    assert c.decided_precision() == pytest.approx(8 / 9, 1e-3)
    assert (c + c).total() == 2 * c.total()
    assert c.as_dict()["matrix"]["unknown"]["sitting"] == 1  # type: ignore[index]
    with pytest.raises(ValueError):
        c.add("lying", "sitting")


class TestPostureLabels:
    def test_store_roundtrip_and_validation(self, tmp_path: Path) -> None:
        path = tmp_path / "posture.json"
        store = PostureStore(path, "clipA", "tester")
        store.put(3, (1.0, 2.0, 30.0, 90.0), "sitting", view="side")
        store.put(3, (1.0, 2.0, 30.0, 90.0), "standing", leaning=True)  # relabel
        PostureStore(path, "clipB", "tester").put(0, (0.0, 0.0, 5.0, 5.0), "unknown")
        labels = load_posture_labels(path)
        assert len(labels.crops) == 2 and labels.for_clip("clipA")[0].posture == "standing"
        assert PostureStore(path, "clipA", "x").labelled() == 1
        label = PostureLabel(clip="c", frame_index=0, box=(0, 0, 1, 1), posture="sitting",
                             labeler="x")  # fmt: skip
        with pytest.raises(ValidationError):
            PostureLabels(crops=(label, label))
        with pytest.raises(ValidationError):
            PostureLabel(clip="c", frame_index=0, box=(5, 0, 1, 1), posture="sitting",
                         labeler="x")  # fmt: skip
        with pytest.raises(ValidationError):
            PostureLabel(clip="c", frame_index=0, box=(0, 0, 1, 1), posture="lying",  # type: ignore[arg-type]
                         labeler="x")  # fmt: skip


# ------------------------------------------------------------------ labelling tool


def load_script(name: str) -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_label_posture_tool_headless(tmp_path: Path) -> None:
    lp = load_script("label_posture")
    video = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter.fourcc(*"MJPG"), 10, (320, 240))
    for i in range(20):
        writer.write(np.full((240, 320, 3), i * 10, np.uint8))
    writer.release()
    items = [lp.Item(0, (10.0, 10.0, 60.0, 200.0)), lp.Item(0, (100.0, 20.0, 160.0, 220.0)),
             lp.Item(10, (10.0, 10.0, 60.0, 200.0))]  # fmt: skip
    store = PostureStore(tmp_path / "p.json", "clip", "tester")
    tool = lp.PostureLabeller(FrameReader(video), items, store)
    try:
        assert tool.render().ndim == 3
        tool.on_key(ord("2"))  # pending tag: side
        tool.on_key(ord("s"))  # sitting -> saved, next
        tool.on_key(ord("t"))
        assert tool.index == 2
        tool.on_key(ord("p"))
        tool.on_key(ord("l"))  # tag an existing label right away
        tool.on_key(ord("j"))  # next unlabelled
        assert tool.index == 2
        tool.on_key(ord("u"))
        assert tool.render().ndim == 3 and tool.message == "All people labelled"
        assert not tool.on_key(ord("q"))
    finally:
        tool.reader.close()
    first, second, third = (store.get(i.frame_index, i.box) for i in items)
    assert first is not None and first.posture == "sitting" and first.view == "side"
    assert second is not None and second.posture == "standing" and second.leaning
    assert third is not None and third.posture == "unknown"
    with pytest.raises(ValueError):
        lp.PostureLabeller(FrameReader(video), [], store)
