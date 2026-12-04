"""Annotation, anonymisation, detection records and offline frame iteration."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest

from restaurant_ai.annotation import BlurMethod, PrivacyFilter, VideoSink, annotate, face_region
from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.annotation.draw import AnnotationStyle, draw_header
from restaurant_ai.camera.offline import iter_video_frames
from restaurant_ai.detection.records import (
    DetectionLogWriter,
    DetectionRecord,
    read_detection_log,
)
from restaurant_ai.detection.types import (
    NUM_KEYPOINTS,
    BoundingBox,
    CocoKeypoint,
    Detection,
    DetectionResult,
    InferenceTiming,
    Keypoints,
)

W, H = 640, 480


def person(
    box: tuple[float, float, float, float], face_points: dict[CocoKeypoint, tuple[float, float]]
) -> Detection:
    xy = np.zeros((NUM_KEYPOINTS, 2), np.float32)
    conf = np.zeros(NUM_KEYPOINTS, np.float32)
    for point, (x, y) in face_points.items():
        xy[point] = (x, y)
        conf[point] = 0.9
    return Detection(0, "person", 0.9, BoundingBox(*box), Keypoints(xy, conf))


def noisy_image(seed: int = 0) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 255, (H, W, 3), dtype=np.uint8)


FRONTAL = person(
    (200, 100, 300, 400),
    {
        CocoKeypoint.NOSE: (250, 140),
        CocoKeypoint.LEFT_EYE: (240, 130),
        CocoKeypoint.RIGHT_EYE: (260, 130),
        CocoKeypoint.LEFT_EAR: (230, 135),
        CocoKeypoint.RIGHT_EAR: (270, 135),
    },
)


class TestFaceRegion:
    def test_covers_all_face_keypoints(self) -> None:
        region = face_region(FRONTAL, W, H)
        assert region is not None
        for x, y in [(250, 140), (240, 130), (260, 130), (230, 135), (270, 135)]:
            assert region.x1 <= x <= region.x2 and region.y1 <= y <= region.y2

    def test_profile_single_keypoint_still_covers_head_area(self) -> None:
        # Profile: only one ear visible, offset to the side of the box.
        profile = person((200, 100, 300, 400), {CocoKeypoint.LEFT_EAR: (285, 140)})
        region = face_region(profile, W, H)
        assert region is not None
        assert region.x1 <= 235 and region.x2 >= 285  # spans head estimate and the ear
        assert region.y1 <= 100

    def test_no_keypoints_uses_top_of_box(self) -> None:
        back_view = Detection(0, "person", 0.9, BoundingBox(200, 100, 300, 400))
        region = face_region(back_view, W, H)
        assert region is not None
        assert region.y1 == 100 and region.y2 <= 100 + 0.35 * 300 + 1

    def test_clipped_to_image(self) -> None:
        edge = person((600, 0, 640, 200), {CocoKeypoint.NOSE: (639, 2)})
        region = face_region(edge, W, H)
        assert region is not None
        assert region.x2 <= W and region.y1 >= 0


class FakeFaces:
    def __init__(self, boxes: list[BoundingBox]) -> None:
        self.boxes = boxes

    def detect(self, image: np.ndarray) -> list[BoundingBox]:
        return self.boxes


class TestPrivacyFilter:
    @pytest.mark.parametrize("method", list(BlurMethod))
    def test_changes_only_face_regions(self, method: BlurMethod) -> None:
        image = noisy_image()
        out = image.copy()
        regions = PrivacyFilter(method).apply(out, [FRONTAL])
        assert len(regions) == 1
        r = regions[0]
        # Same rounding as the implementation: floor the start, ceil the end.
        inside = (slice(int(r.y1), int(np.ceil(r.y2))), slice(int(r.x1), int(np.ceil(r.x2))))
        assert not np.array_equal(out[inside], image[inside])
        mask = np.ones((H, W), bool)
        mask[inside] = False
        assert np.array_equal(out[mask], image[mask])

    def test_pixelation_destroys_detail(self) -> None:
        image = noisy_image()
        out = image.copy()
        r = PrivacyFilter(BlurMethod.PIXELATE).apply(out, [FRONTAL])[0]
        roi = out[int(r.y1) : int(r.y2), int(r.x1) : int(r.x2)]
        # Noise has ~all-unique pixels; ~8x8 blocks leave very few distinct colours.
        assert len(np.unique(roi.reshape(-1, 3), axis=0)) <= 100

    def test_face_detector_catches_people_pose_missed(self) -> None:
        image = noisy_image()
        out = image.copy()
        missed_face = BoundingBox(20, 20, 60, 70)
        regions = PrivacyFilter(face_detector=FakeFaces([missed_face])).apply(out, [])
        assert len(regions) == 1
        assert regions[0].x1 < 20 and regions[0].x2 > 60  # padded
        assert not np.array_equal(out[20:70, 20:60], image[20:70, 20:60])

    def test_repository_privacy_config(self) -> None:
        config = load_privacy_config()
        assert config.method is BlurMethod.PIXELATE
        assert config.face_detector.enabled
        assert config.candidate_conf is not None
        assert config.candidate_conf < 0.25  # below the counting threshold in models.json


class TestAnnotate:
    def test_returns_copy_and_draws(self) -> None:
        image = np.zeros((H, W, 3), np.uint8)
        out = annotate(image, [FRONTAL], "People: 1")
        assert out is not image
        assert not image.any()  # input untouched
        assert out.any()

    def test_privacy_none_draws_without_blurring(self) -> None:
        image = noisy_image()
        a = annotate(image, [FRONTAL], privacy=None, style=AnnotationStyle(draw_skeleton=False))
        region = face_region(FRONTAL, W, H)
        assert region is not None
        # Inside the person box (below its top outline, inside its side outlines) and within
        # the face region: pixels must be untouched when anonymisation is disabled.
        inner = (slice(105, int(region.y2) - 2), slice(205, 295))
        assert np.array_equal(a[inner], image[inner])

    def test_anonymise_list_overrides_drawn_people(self) -> None:
        """Low-confidence candidates are anonymised but not drawn."""
        image = noisy_image()
        style = AnnotationStyle(draw_skeleton=False)
        privacy = PrivacyFilter(BlurMethod.PIXELATE)
        region = face_region(FRONTAL, W, H)
        assert region is not None
        inner = (slice(105, int(region.y2) - 2), slice(205, 295))
        drawn_only = annotate(image, [], privacy=privacy, style=style)
        assert np.array_equal(drawn_only[inner], image[inner])  # nobody to anonymise
        hidden = annotate(image, [], privacy=privacy, style=style, anonymise=[FRONTAL])
        assert not np.array_equal(hidden[inner], image[inner])
        assert np.array_equal(hidden[300:, :], image[300:, :])  # nothing drawn elsewhere

    def test_header_never_exceeds_image(self) -> None:
        image = np.zeros((100, 200, 3), np.uint8)
        draw_header(image, "x" * 500, AnnotationStyle())
        assert image.shape == (100, 200, 3)


def _result(n: int) -> DetectionResult:
    return DetectionResult(
        tuple([FRONTAL] * n), W, H, InferenceTiming(1.0, 10.0, 2.0), "yolo26s-pose@960"
    )


class TestRecords:
    def test_roundtrip(self, tmp_path: Path) -> None:
        ts = datetime(2026, 1, 1, tzinfo=UTC)
        with DetectionLogWriter(tmp_path / "d.jsonl") as log:
            for i in range(3):
                log.write(
                    DetectionRecord.from_result("cam01", i, ts + timedelta(seconds=i), _result(i))
                )
        records = read_detection_log(tmp_path / "d.jsonl")
        assert [r.people_count for r in records] == [0, 1, 2]
        assert records[2].timestamp == ts + timedelta(seconds=2)
        assert records[1].people[0].keypoints_visible == 5
        assert records[1].total_ms == pytest.approx(13.0)

    def test_rejects_unknown_version(self) -> None:
        record = DetectionRecord.from_result("c", 0, datetime(2026, 1, 1, tzinfo=UTC), _result(1))
        data = record.as_dict() | {"v": 99}
        with pytest.raises(ValueError, match="version"):
            DetectionRecord.from_dict(data)


@pytest.fixture
def tiny_video(tmp_path: Path) -> Path:
    path = tmp_path / "tiny.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10, (64, 48))
    for i in range(20):
        writer.write(np.full((48, 64, 3), i * 10, np.uint8))
    writer.release()
    return path


class TestOfflineFrames:
    def test_every_frame_in_order(self, tiny_video: Path) -> None:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        frames = list(iter_video_frames(tiny_video, start_time=start))
        assert [f.sequence for f in frames] == list(range(20))
        assert frames[10].timestamp == start + timedelta(seconds=1)

    def test_stride_and_limit(self, tiny_video: Path) -> None:
        frames = list(iter_video_frames(tiny_video, stride=5, max_frames=3))
        assert [f.sequence for f in frames] == [0, 5, 10]

    def test_invalid_args(self, tiny_video: Path, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            list(iter_video_frames(tiny_video, stride=0))
        with pytest.raises(ValueError):
            list(iter_video_frames(tiny_video, start_time=datetime(2026, 1, 1)))
        with pytest.raises(OSError):
            list(iter_video_frames(tmp_path / "missing.mp4"))


class TestVideoSink:
    def test_writes_readable_video(self, tmp_path: Path) -> None:
        with VideoSink(tmp_path / "out", 10, (64, 48)) as sink:
            for i in range(10):
                sink.write(np.full((48, 64, 3), i * 20, np.uint8))
        capture = cv2.VideoCapture(str(sink.path))
        assert int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) == 10
        capture.release()
        assert sink.actual_codec is not None  # verified by reading the file back

    def test_actual_codec_reported_when_opencv_substitutes(self, tmp_path: Path) -> None:
        with VideoSink(tmp_path / "out", 10, (64, 48), codecs=(("MJPG", ".avi"),)) as sink:
            sink.write(np.zeros((48, 64, 3), np.uint8))
        assert sink.actual_codec == "MJPG"

    def test_rejects_wrong_size(self, tmp_path: Path) -> None:
        with (
            VideoSink(tmp_path / "out", 10, (64, 48), codecs=(("MJPG", ".avi"),)) as sink,
            pytest.raises(ValueError),
        ):
            sink.write(np.zeros((10, 10, 3), np.uint8))

    @pytest.mark.skipif(sys.platform != "win32", reason="Media Foundation is Windows-only")
    def test_windows_h264_via_media_foundation_without_openh264_error(
        self, tmp_path: Path, capfd: pytest.CaptureFixture[str]
    ) -> None:
        with VideoSink(tmp_path / "out", 3, (64, 48)) as sink:
            sink.write(np.zeros((48, 64, 3), np.uint8))
        assert sink.codec == "avc1" and sink.backend == "MSMF"
        assert sink.actual_codec is not None and sink.actual_codec.lower() in {"avc1", "h264"}
        err = capfd.readouterr().err
        assert "openh264" not in err.lower(), err

    def test_no_codec_available(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError):
            VideoSink(tmp_path / "out", 10, (64, 48), codecs=(("avc1", ".bogus"),))
