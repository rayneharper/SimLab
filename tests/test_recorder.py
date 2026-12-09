"""core.recorder 采集与落库单元测试。"""

from __future__ import annotations

import csv
import json
import threading
import time
from pathlib import Path

import pytest

from core.recorder import Recorder
from core.replay_source import ReplaySource
from core.ros_bridge import (
    EventRecord,
    Snapshot,
    StatusView,
    TaskInfo,
    TaskTarget,
)
from storage.dao import Storage


@pytest.fixture
def store(tmp_path: Path):
    s = Storage(tmp_path / "test.db", telemetry_batch_size=2)
    yield s
    s.close()


def make_status(phase: str = "deploy", progress: str = "0/1") -> StatusView:
    return StatusView(
        phase=phase,
        task_progress=progress,
        base_x=1.0,
        base_y=2.0,
        base_yaw_deg=90.0,
        cmd_lin=0.2,
        cmd_ang=0.1,
        raw={"phase": phase, "task_progress": progress},
    )


def make_event(seq: int, etype: str, **data) -> EventRecord:
    return EventRecord(seq=seq, type=etype, t=None, tick=None,
                       data=data, rx_mono=float(seq))


def make_snapshot(
    status_count: int,
    *,
    phase: str = "deploy",
    progress: str = "0/1",
    events=(),
    task: TaskInfo | None = None,
    trajectory=(),
) -> Snapshot:
    return Snapshot(
        connected=True,
        waiting_task=False,
        has_status_ever=True,
        last_status_age=0.1,
        status=make_status(phase, progress),
        task=task,
        global_map=None,
        events=tuple(events),
        trajectory=tuple(trajectory),
        scan_points=(),
        joints={},
        status_count=status_count,
        event_count=len(events),
        error_count=0,
        last_error=None,
    )


class FakeSource:
    def __init__(self, snapshots):
        self.snapshots = snapshots

    def snapshot(self):
        return self.snapshots[-1]


class SequencedSource:
    """每次 snapshot() 返回下一帧，便于测试后台采集线程。"""

    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.index = 0
        self.lock = threading.Lock()

    def snapshot(self):
        with self.lock:
            snap = self.snapshots[min(self.index, len(self.snapshots) - 1)]
            self.index += 1
            return snap


TASK = TaskInfo(
    schema_version=1,
    run_prefix="run_test",
    count=1,
    targets=(TaskTarget(id="item_run_test_01", kind="pingguo"),),
)


def test_ingest_dedup_and_persist(store: Storage, tmp_path: Path):
    event = make_event(1, "grasp_success", kind="pingguo")
    s1 = make_snapshot(5, events=(event,), task=TASK,
                       trajectory=[(0.0, 0.0), (0.1, 0.0)])
    s2 = make_snapshot(10, phase="done", progress="1/1", events=(event,),
                       task=TASK, trajectory=[(0.0, 0.0), (3.0, 0.0),
                                              (3.0, 4.0)])
    run_dir = tmp_path / "run_r1"

    recorder = Recorder(
        FakeSource([s2]), run_id="r1", run_dir=run_dir, storage=store,
        seed=23, tasks="product_001", threaded=False, clock=lambda: 100.0)
    recorder.start()
    recorder.ingest(s1)
    recorder.ingest(s1)       # 重复帧应被去重
    recorder.ingest(s2)

    assert recorder.telemetry_count == 2
    assert recorder.event_count == 1
    assert [t["tick"] for t in store.query_telemetry("r1")] == [5, 10]
    assert len(store.query_tasks("r1")) == 1
    assert store.query_events("r1")[0]["type"] == "grasp_success"

    result = recorder.finalize(terminal_state="Archived")
    assert result.outcome == "success"
    run = store.get_run("r1")
    assert run["outcome"] == "success"
    assert (run["success_count"], run["failed_count"],
            run["total_count"]) == (1, 0, 1)
    assert run["path_length_m"] == pytest.approx(7.0)

    assert (run_dir / "summary.json").exists()
    assert len((run_dir / "status.jsonl").read_text(
        encoding="utf-8").splitlines()) == 2
    assert len((run_dir / "event.jsonl").read_text(
        encoding="utf-8").splitlines()) == 1
    summary = json.loads((run_dir / "summary.json").read_text(
        encoding="utf-8"))
    assert summary["outcome"] == "success"
    assert summary["items"][0]["kind"] == "pingguo"
    assert json.loads((run_dir / "tasks.json").read_text(
        encoding="utf-8"))["count"] == 1


def test_partial_run_written_to_db(store: Storage, tmp_path: Path):
    task = TaskInfo(
        count=2,
        targets=(TaskTarget("item_run_x_01", "pingguo"),
                 TaskTarget("item_run_x_02", "kele")),
    )
    events = (
        make_event(1, "grasp_success", kind="pingguo"),
        make_event(2, "grasp_failed_empty_gripper", kind="kele"),
    )
    snap = make_snapshot(3, phase="done", progress="OK:1 Fail:1 All:2",
                         events=events, task=task)

    recorder = Recorder(
        FakeSource([snap]), run_id="r2", run_dir=tmp_path / "run_r2",
        storage=store, threaded=False, clock=lambda: 200.0)
    recorder.start()
    recorder.ingest(snap)
    result = recorder.finalize(terminal_state="Archived")

    assert result.outcome == "partial"
    run = store.get_run("r2")
    assert (run["success_count"], run["failed_count"],
            run["total_count"]) == (1, 1, 2)
    tasks = store.query_tasks("r2")
    assert [t["kind"] for t in tasks] == ["pingguo", "kele"]

    csv_path = tmp_path / "runs.csv"
    assert store.export_runs_csv(csv_path) == 1
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    assert rows[0]["outcome"] == "partial"


def test_finalize_is_idempotent(store: Storage, tmp_path: Path):
    snap = make_snapshot(1, phase="done", progress="1/1",
                         events=(make_event(1, "grasp_success",
                                            kind="pingguo"),),
                         task=TASK)
    recorder = Recorder(
        FakeSource([snap]), run_id="r3", run_dir=tmp_path / "run_r3",
        storage=store, threaded=False, clock=lambda: 300.0)
    recorder.start()
    recorder.ingest(snap)

    first = recorder.finalize(terminal_state="Archived")
    second = recorder.finalize(terminal_state="Archived")
    assert second is first
    assert store.run_count() == 1
    assert len(store.query_telemetry("r3")) == 1


def test_db_write_failure_does_not_break_finalize(
        store: Storage, tmp_path: Path):
    snap = make_snapshot(1, phase="done", progress="1/1",
                         events=(make_event(1, "grasp_success",
                                            kind="pingguo"),),
                         task=TASK)
    recorder = Recorder(
        FakeSource([snap]), run_id="r4", run_dir=tmp_path / "run_r4",
        storage=store, threaded=False, clock=lambda: 400.0)
    recorder.start()
    recorder.ingest(snap)

    def boom(*args, **kwargs):
        raise RuntimeError("db write failed")

    store.update_run_result = boom  # type: ignore[method-assign]
    result = recorder.finalize(terminal_state="Archived")

    assert result.outcome == "success"
    assert (tmp_path / "run_r4" / "summary.json").exists()


def test_background_thread_collects_all_frames(store: Storage,
                                               tmp_path: Path):
    snapshots = []
    for tick in range(1, 7):
        events = [make_event(1, "grasp_success", kind="pingguo")]
        events.extend(make_event(seq, "detection_batch", n=seq)
                      for seq in range(2, tick + 1))
        snapshots.append(make_snapshot(
            tick,
            phase="done" if tick == 6 else "deploy",
            progress="1/1" if tick == 6 else "0/1",
            events=tuple(events), task=TASK,
            trajectory=[(0.0, 0.0), (float(tick), 0.0)]))

    recorder = Recorder(
        SequencedSource(snapshots), run_id="r5",
        run_dir=tmp_path / "run_r5", storage=store,
        threaded=True, interval_s=0.01, clock=lambda: 500.0)
    recorder.start()

    deadline = time.time() + 2.0
    while recorder.telemetry_count < 6 and time.time() < deadline:
        time.sleep(0.01)
    result = recorder.finalize(terminal_state="Archived")

    assert recorder.telemetry_count == 6
    assert recorder.event_count == 6
    assert result.outcome == "success"
    assert len(store.query_telemetry("r5")) == 6
    assert len(store.query_events("r5")) == 6


def test_replay_source_end_to_end(store: Storage, tmp_path: Path):
    source = ReplaySource(speed=500.0)
    source.start()
    recorder = Recorder(
        source, run_id="r6", run_dir=tmp_path / "run_r6",
        storage=store, threaded=False)
    recorder.start()

    deadline = time.time() + 5.0
    while not source.finished and time.time() < deadline:
        recorder.ingest(source.snapshot())
        time.sleep(0.005)
    recorder.ingest(source.snapshot())
    result = recorder.finalize(terminal_state="Archived")

    assert source.finished
    assert result.outcome == "success"
    assert (result.success_count, result.total_count) == (1, 1)
    assert recorder.event_count == 36
    assert result.items[0].kind == "sanmingzhi"
    assert recorder.path_length_m > 15.0
    assert len(store.query_telemetry("r6")) == recorder.telemetry_count
