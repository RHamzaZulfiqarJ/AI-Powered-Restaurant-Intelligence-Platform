"""Evaluation harness (Module 1.7): ground-truth formats, scorers, labelling logic, runner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.core.files import atomic_write_text
from restaurant_ai.core.paths import project_root
from restaurant_ai.detection.records import DetectionLogWriter, DetectionRecord, PersonRecord
from restaurant_ai.detection.types import BoundingBox
from restaurant_ai.evaluation.counting import replay_counts
from restaurant_ai.evaluation.ground_truth import (
    BoxLabels,
    FrameBoxes,
    TableStateLabel,
    load_box_labels,
    load_table_state_labels,
    save_box_labels,
    save_table_state_labels,
)
from restaurant_ai.evaluation.labelling import (
    BoxStore,
    CountStore,
    FrameReader,
    TableEntry,
    TableStore,
    box_at,
    label_positions,
    normalise_box,
)
from restaurant_ai.evaluation.matching import match_boxes_with_ignore
from restaurant_ai.evaluation.table_scoring import SessionGroup, score_table_states
from restaurant_ai.occupancy.states import TableState as S

T0 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def lab(t: float, state: S, seated: int = 0, table: str = "T1", clip: str = "c") -> TableStateLabel:
    return TableStateLabel(clip, t, table, state, seated, "test")


# ------------------------------------------------------------------ ground truth


class TestGroundTruthFiles:
    def test_box_labels_roundtrip_sorted(self, tmp_path: Path) -> None:
        frames = (
            FrameBoxes(clip="c", frame_index=5, people=((1, 2, 30, 40),), labeler="me"),
            FrameBoxes(clip="c", frame_index=0, ignore=((0, 0, 10, 10),), labeler="me"),
        )
        path = tmp_path / "boxes.json"
        save_box_labels(path, BoxLabels(frames=frames))
        loaded = load_box_labels(path)
        assert [f.frame_index for f in loaded.frames] == [0, 5]
        assert loaded.for_clip("c")[5].people == ((1, 2, 30, 40),)

    @pytest.mark.parametrize("box", [(10, 0, 5, 20), (0, 10, 20, 10), (-1, 0, 5, 5)])
    def test_invalid_box_rejected(self, box: tuple[float, float, float, float]) -> None:
        with pytest.raises(ValidationError, match="invalid box"):
            FrameBoxes(clip="c", frame_index=0, people=(box,), labeler="me")

    def test_duplicate_frames_rejected(self) -> None:
        f = FrameBoxes(clip="c", frame_index=1, labeler="me")
        with pytest.raises(ValidationError, match="duplicate"):
            BoxLabels(frames=(f, f))

    def test_table_labels_roundtrip(self, tmp_path: Path) -> None:
        path = tmp_path / "t.csv"
        labels = [lab(10, S.OCCUPIED, 2), lab(0, S.EMPTY), lab(0, S.AWAY, 0, table="T2")]
        save_table_state_labels(path, labels)
        assert load_table_state_labels(path) == sorted(labels, key=lambda x: (x.time_s, x.table_id))

    def test_unknown_state_reports_line(self, tmp_path: Path) -> None:
        path = tmp_path / "t.csv"
        path.write_text(
            "clip,time_s,table_id,state,seated_count,labeler\nc,0,T1,empty,0,me\nc,10,T1,busy,1,me\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match=r"t\.csv:3"):
            load_table_state_labels(path)

    def test_duplicate_and_missing_columns(self, tmp_path: Path) -> None:
        dup = tmp_path / "d.csv"
        save_table_state_labels(dup, [lab(0, S.EMPTY)])
        dup.write_text(
            dup.read_text(encoding="utf-8") + "c,0.000,T1,empty,0,me\n", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="duplicate"):
            load_table_state_labels(dup)
        bad = tmp_path / "b.csv"
        bad.write_text("clip,time_s,state\n", encoding="utf-8")
        with pytest.raises(ValueError, match="missing columns"):
            load_table_state_labels(bad)

    def test_negative_values_rejected(self) -> None:
        with pytest.raises(ValueError, match="negative"):
            lab(-1, S.EMPTY)
        with pytest.raises(ValueError, match="negative"):
            lab(0, S.OCCUPIED, -2)

    def test_atomic_write_leaves_no_temp_file(self, tmp_path: Path) -> None:
        path = tmp_path / "sub" / "f.txt"
        atomic_write_text(path, "a")
        atomic_write_text(path, "b")
        assert path.read_text(encoding="utf-8") == "b"
        assert [p.name for p in path.parent.iterdir()] == ["f.txt"]


# ---------------------------------------------------------------------- matching


class TestIgnoreMatching:
    GT = BoundingBox(0, 0, 100, 200)
    IGNORE = BoundingBox(500, 0, 700, 300)

    def test_prediction_inside_ignore_region_is_not_a_false_positive(self) -> None:
        preds = [BoundingBox(1, 1, 101, 201), BoundingBox(520, 20, 600, 200)]
        m = match_boxes_with_ignore(preds, [self.GT], [self.IGNORE])
        assert (m.true_positives, m.false_positives, m.false_negatives) == (1, 0, 0)

    def test_mostly_outside_ignore_is_still_false_positive(self) -> None:
        preds = [BoundingBox(650, 0, 800, 100)]  # one third inside the ignore region
        m = match_boxes_with_ignore(preds, [], [self.IGNORE])
        assert m.false_positives == 1

    def test_ignore_never_creates_false_negatives(self) -> None:
        m = match_boxes_with_ignore([], [self.GT], [self.IGNORE])
        assert (m.false_negatives, m.recall) == (1, 0.0)

    def test_without_ignore_equals_plain_matching(self) -> None:
        m = match_boxes_with_ignore([BoundingBox(300, 0, 400, 100)], [self.GT])
        assert (m.true_positives, m.false_positives, m.false_negatives) == (0, 1, 1)


# ----------------------------------------------------------------- table scoring


class TestTableScoring:
    LABELS = (
        lab(0, S.EMPTY),
        lab(10, S.EMPTY),
        lab(20, S.OCCUPIED, 2),
        lab(30, S.OCCUPIED, 2),
        lab(40, S.AWAY, 0),
        lab(50, S.NEEDS_CLEANING),
        lab(60, S.EMPTY),
    )

    def test_perfect_predictions(self) -> None:
        score = score_table_states(self.LABELS, self.LABELS)
        assert (score.accuracy, score.session_accuracy, score.seated_mae) == (1.0, 1.0, 0.0)
        assert score.false_occupied == score.false_empty == 0
        # 2 session transitions: start at 20 s, end at 50 s (away -> needs_cleaning)
        assert [(t.to_group, t.delay_s) for t in score.transitions] == [
            (SessionGroup.SESSION, 0.0),
            (SessionGroup.NO_SESSION, 0.0),
        ]

    def test_delayed_system(self) -> None:
        preds = [lab(0, S.EMPTY), lab(27, S.OCCUPIED, 2), lab(41, S.OCCUPIED, 2),
                 lab(56, S.NEEDS_CLEANING), lab(65, S.EMPTY)]  # fmt: skip
        score = score_table_states(self.LABELS, preds)
        assert [t.delay_s for t in score.transitions] == [7.0, 6.0]
        assert score.false_empty == 1  # 20 s: occupied, prediction still empty
        assert score.false_occupied == 1  # 50 s: needs cleaning, prediction still occupied
        assert score.delay_stats()["max_s"] == 7.0

    def test_predictions_are_causal(self) -> None:
        # A prediction made 1 s after a label must not be used for that label.
        score = score_table_states([lab(20, S.OCCUPIED, 1)], [lab(21, S.OCCUPIED, 1)])
        assert score.exact_correct == 0
        assert score.confusion == {("occupied", "missing"): 1}
        assert score.undecided_or_missing == 1

    def test_missed_transition(self) -> None:
        score = score_table_states(self.LABELS[:3], [lab(0, S.EMPTY)], max_transition_delay_s=60)
        assert score.missed_transitions == 1

    def test_change_event_predictions_already_in_new_state(self) -> None:
        # System switched to occupied at 15 s (between labels 10 and 20) and emits no more events.
        score = score_table_states(self.LABELS[:3], [lab(0, S.EMPTY), lab(15, S.OCCUPIED, 2)])
        assert [t.delay_s for t in score.transitions] == [-5.0]

    def test_undecided_predictions(self) -> None:
        score = score_table_states([lab(0, S.OCCUPIED, 2)], [lab(0, S.UNKNOWN)])
        assert (score.undecided_or_missing, score.false_empty, score.session_accuracy) == (
            1,
            0,
            0.0,
        )

    def test_tables_and_clips_are_independent(self) -> None:
        labels = [lab(0, S.OCCUPIED, 1, table="T1"), lab(0, S.EMPTY, table="T2")]
        preds = [lab(0, S.EMPTY, table="T1"), lab(0, S.OCCUPIED, 1, table="T2", clip="other")]
        score = score_table_states(labels, preds)
        assert score.false_empty == 1
        assert score.confusion[("empty", "missing")] == 1

    def test_as_dict_is_json_serialisable(self) -> None:
        json.dumps(score_table_states(self.LABELS, self.LABELS).as_dict())


# ---------------------------------------------------------------------- labelling


@pytest.fixture
def tiny_video(tmp_path: Path) -> Path:
    path = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10.0, (64, 48))
    for i in range(30):
        writer.write(np.full((48, 64, 3), i * 8, np.uint8))
    writer.release()
    return path


class TestLabellingLogic:
    def test_positions(self) -> None:
        assert label_positions(360, 24.0, 10.0) == [0, 240]
        assert label_positions(360, 24.0, 1.0) == [round(i * 24) for i in range(15)]
        assert label_positions(100, 10.0, 3.0, start_s=1.0) == [10, 40, 70]
        with pytest.raises(ValueError):
            label_positions(0, 24.0, 10.0)
        with pytest.raises(ValueError):
            label_positions(100, 24.0, 0)

    def test_box_at_prefers_smallest(self) -> None:
        boxes = [(0, 0, 100, 100), (40, 40, 60, 60)]
        assert box_at(boxes, 50, 50) == 1
        assert box_at(boxes, 10, 10) == 0
        assert box_at(boxes, 500, 500) is None

    def test_normalise_box(self) -> None:
        assert normalise_box(50, 60, 10, 5, 40, 100) == (10, 5, 40, 60)  # reordered + clipped
        assert normalise_box(10, 10, 12, 50, 100, 100) is None  # accidental click

    def test_frame_reader_exact_forward_and_backward(self, tiny_video: Path) -> None:
        reader = FrameReader(tiny_video, cache_size=2)
        try:
            for index in (3, 17, 5, 29, 0):
                value = int(reader.read(index)[0, 0, 0])
                assert abs(value - index * 8) <= 6, (index, value)  # MJPG is lossy
            with pytest.raises(IndexError):
                reader.read(30)
        finally:
            reader.close()

    def test_count_store_resume_keeps_other_clips(self, tmp_path: Path) -> None:
        path = tmp_path / "counts.csv"
        CountStore(path, "a", "me").put(0, 3, 1, 2)
        CountStore(path, "b", "me").put(5, 1)
        store = CountStore(path, "a", "you")
        assert store.labelled() == {0}
        store.put(10, 4)
        rows = path.read_text(encoding="utf-8").splitlines()
        assert len(rows) == 4  # header + a/0 + a/10 + b/5
        with pytest.raises(ValueError):
            store.put(1, 2, 0, 3)  # seated > certain

    def test_box_store_resume(self, tmp_path: Path) -> None:
        path = tmp_path / "boxes.json"
        BoxStore(path, "a", "me").put(3, [(0, 0, 10, 20)], prefilled=True)
        store = BoxStore(path, "a", "me")
        saved = store.get(3)
        assert saved is not None and saved.prefilled and store.labelled() == {3}

    def test_table_store_time_mapping(self, tmp_path: Path) -> None:
        path = tmp_path / "t.csv"
        store = TableStore(path, "a", "me", fps=24.0)
        store.put(240, {"T1": TableEntry(S.OCCUPIED, 2), "T2": TableEntry(S.EMPTY, 0)})
        reloaded = TableStore(path, "a", "me", fps=24.0)
        assert reloaded.labelled() == {240}
        assert reloaded.get(240)["T1"] == TableEntry(S.OCCUPIED, 2)
        assert load_table_state_labels(path)[0].time_s == 10.0


# ------------------------------------------------------------------------- runner


def _record(frame: int, boxes: list[tuple[float, float, float, float]]) -> DetectionRecord:
    return DetectionRecord(
        camera_id="offline",
        frame_index=frame,
        timestamp=T0 + timedelta(seconds=frame / 10),
        model="m",
        people=tuple(PersonRecord(b, 0.9, 10) for b in boxes),
        inference_ms=1.0,
        total_ms=2.0,
    )


def test_replay_counts_matches_logged_people() -> None:
    log = [_record(i, [(0, 0, 10, 10), (20, 0, 30, 10)]) for i in range(5)]
    replay = replay_counts(log, min_confidence=0.25, duplicate_iou=0.7, window_s=1.0)
    assert replay.raw == replay.smoothed == (2, 2, 2, 2, 2)
    assert replay.duplicate_merges == 0


def test_runner_end_to_end(tmp_path: Path) -> None:
    root = tmp_path / "detections"
    (root / "clipA").mkdir(parents=True)
    a, b, fp = (0, 0, 100, 200), (300, 0, 400, 200), (600, 0, 700, 200)
    with DetectionLogWriter(root / "clipA" / "detections.jsonl") as writer:
        for i in range(20):
            writer.write(_record(i, [a, b, fp] if i == 10 else [a, b]))
    counts = tmp_path / "counts.csv"
    counts.write_text(
        "clip,frame_index,people_certain,people_uncertain,seated_certain,labeler,notes\n"
        "clipA,0,2,0,0,t,\nclipA,10,2,0,0,t,\nmissing,0,1,0,0,t,\n",
        encoding="utf-8",
    )
    boxes = tmp_path / "boxes.json"
    save_box_labels(boxes, BoxLabels(frames=(
        FrameBoxes(clip="clipA", frame_index=10, people=(a, b), labeler="t"),
        FrameBoxes(clip="clipA", frame_index=12, people=(a,), ignore=(b,), labeler="t"),
    )))  # fmt: skip
    out = tmp_path / "out"
    env = {**os.environ, "PYTHONNOUSERSITE": "1"}
    subprocess.run(
        [sys.executable, str(project_root() / "scripts" / "run_evaluation.py"), "--name", "t",
         "--counts", str(counts), "--boxes", str(boxes), "--detections-root", str(root),
         "--out-dir", str(out)],
        check=True, capture_output=True, env=env,
    )  # fmt: skip
    report = json.loads((out / "t.json").read_text(encoding="utf-8"))
    clip = report["counts"]["clips"]["clipA"]
    assert clip["raw"]["within_band"] == 1  # frame 10 has an extra (false) person
    assert clip["smoothed"]["within_band"] == 2  # the median removes it
    assert report["counts"]["clips"]["missing"]["skipped"] == "no detection log"
    total = report["boxes"]["total"]
    assert (total["tp"], total["fp"], total["fn"]) == (3, 1, 0)  # b in frame 12 is ignored
    assert "clipA" in report["logs"]
    assert (out / "t.md").read_text(encoding="utf-8").startswith("# Evaluation")


# ------------------------------------------------------- labelling tool (headless)


def _load_label_clip() -> object:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "label_clip", project_root() / "scripts" / "label_clip.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["label_clip"] = module  # @dataclass in the script looks its module up
    spec.loader.exec_module(module)
    return module


def _labeller(mode: str, video: Path, out: Path, **extra: object) -> object:
    import argparse

    module: object = _load_label_clip()
    options: dict[str, object] = {
        "mode": mode, "video": video, "out": out, "labeler": "t", "every": 1.0,
        "tables": None, "prefill": None, "prefill_conf": 0.25,
    }  # fmt: skip
    options.update(extra)
    return module.Labeller(argparse.Namespace(**options))  # type: ignore[attr-defined]


def _keys(labeller: object, text: str) -> None:
    for ch in text:
        assert labeller.on_key(ord(ch))  # type: ignore[attr-defined]


class TestLabelClipHeadless:
    """Drives the GUI tool's key/mouse handlers and renderer without opening a window."""

    def test_counts_mode(self, tiny_video: Path, tmp_path: Path) -> None:
        out = tmp_path / "counts.csv"
        tool = _labeller("counts", tiny_video, out)
        _keys(tool, "2u")  # uncertain before certain: refused
        assert not out.exists()
        _keys(tool, "3c1u2s")  # certain 3, uncertain 1, seated 2
        _keys(tool, "a")  # accept -> next position
        assert tool.frame_index == 10  # type: ignore[attr-defined]
        _keys(tool, "a")  # nothing set here: refused, stays
        assert tool.frame_index == 10  # type: ignore[attr-defined]
        assert tool.render().shape[2] == 3  # type: ignore[attr-defined]
        row = CountStore(out, "clip", "t").get(0)
        assert row is not None
        assert (row["people_certain"], row["people_uncertain"], row["seated_certain"]) == (
            "3", "1", "2",
        )  # fmt: skip

    def test_boxes_mode_mouse(self, tiny_video: Path, tmp_path: Path) -> None:
        out = tmp_path / "boxes.json"
        tool: object = _labeller("boxes", tiny_video, out)
        mouse = tool.on_mouse  # type: ignore[attr-defined]
        mouse(cv2.EVENT_LBUTTONDOWN, 5, 5, 0, None)
        mouse(cv2.EVENT_LBUTTONUP, 30, 40, 0, None)  # person
        mouse(cv2.EVENT_LBUTTONDOWN, 40, 5, cv2.EVENT_FLAG_CTRLKEY, None)
        mouse(cv2.EVENT_LBUTTONUP, 60, 30, cv2.EVENT_FLAG_CTRLKEY, None)  # ignore region
        mouse(cv2.EVENT_LBUTTONDOWN, 1, 1, 0, None)
        mouse(cv2.EVENT_LBUTTONUP, 2, 2, 0, None)  # accidental click: no box
        tool.render()  # type: ignore[attr-defined]
        _keys(tool, "pa")  # stay at position 0, accept
        saved = load_box_labels(out).for_clip("clip")[0]
        assert saved.people == ((5, 5, 30, 40),)
        assert saved.ignore == ((40, 5, 60, 30),)
        assert not saved.prefilled

    def test_boxes_prefill_and_delete(self, tiny_video: Path, tmp_path: Path) -> None:
        log = tmp_path / "detections.jsonl"
        with DetectionLogWriter(log) as writer:
            writer.write(_record(0, [(2, 2, 20, 30), (30, 2, 60, 40)]))
        tool: object = _labeller("boxes", tiny_video, tmp_path / "b.json", prefill=log)
        assert "prefilled" in tool.mode_line()  # type: ignore[attr-defined]
        tool.on_mouse(cv2.EVENT_RBUTTONDOWN, 10, 10, 0, None)  # type: ignore[attr-defined]
        _keys(tool, "a")
        saved = load_box_labels(tmp_path / "b.json").for_clip("clip")[0]
        assert saved.people == ((30, 2, 60, 40),) and saved.prefilled

    def test_tables_mode(self, tiny_video: Path, tmp_path: Path) -> None:
        out = tmp_path / "t.csv"
        tool: object = _labeller("tables", tiny_video, out, tables="T1,T2")
        _keys(tool, "o2s")  # T1 occupied, 2 seated
        _keys(tool, "a")  # T2 missing: refused
        assert not out.exists()
        _keys(tool, "]e")  # T2 empty
        _keys(tool, "a")
        assert tool.frame_index == 10  # type: ignore[attr-defined]
        assert "T1=occupied/2" in tool.mode_line()  # type: ignore[attr-defined]  # draft carried over
        _keys(tool, "[w0sa")  # T1 away, 0 seated, accept
        labels = {(x.time_s, x.table_id): x for x in load_table_state_labels(out)}
        assert labels[(0.0, "T1")].state is S.OCCUPIED and labels[(0.0, "T1")].seated_count == 2
        assert labels[(1.0, "T1")].state is S.AWAY
        assert labels[(1.0, "T2")].state is S.EMPTY

    def test_quit_key(self, tiny_video: Path, tmp_path: Path) -> None:
        tool: object = _labeller("counts", tiny_video, tmp_path / "c.csv")
        assert not tool.on_key(ord("q"))  # type: ignore[attr-defined]


def test_unaccepted_box_edits_survive_navigation(tiny_video: Path, tmp_path: Path) -> None:
    out = tmp_path / "b.json"
    tool: object = _labeller("boxes", tiny_video, out)
    tool.on_mouse(cv2.EVENT_LBUTTONDOWN, 5, 5, 0, None)  # type: ignore[attr-defined]
    tool.on_mouse(cv2.EVENT_LBUTTONUP, 30, 40, 0, None)  # type: ignore[attr-defined]
    assert "UNSAVED" in tool.mode_line()  # type: ignore[attr-defined]
    _keys(tool, "np")  # away and back without accepting
    assert tool.box_draft.people == [(5, 5, 30, 40)]  # type: ignore[attr-defined]
    assert tool.unsaved_positions() == [0]  # type: ignore[attr-defined]
    assert not out.exists()  # nothing saved until accepted
    _keys(tool, "pa")  # P at first position must not discard the draft
    assert load_box_labels(out).for_clip("clip")[0].people == ((5, 5, 30, 40),)
    assert tool.unsaved_positions() == []  # type: ignore[attr-defined]
