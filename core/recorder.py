"""单局采集与落库（Step 6）。

在编排期间按固定间隔轮询数据源快照（``RosBridge`` / ``ReplaySource`` 同构）：

- telemetry 以 ``status_count`` 为 tick 去重，写入 SQLite；
- 事件按 ``seq`` 增量收集，同时进入内存供判定器使用；
- 订单（task）首次出现时写入 tasks 表；
- 结束时写 ``runs/<run_id>/`` 下的 ``status.jsonl`` / ``event.jsonl`` /
  ``tasks.json`` / ``summary.json``，调用 ``judge_run`` 判定并更新 runs 表。

设计约束：
- 采集线程与 UI/判定分离；I/O 失败只记录日志，不影响编排器清理；
- 数据源生命周期由调用方管理，Recorder 不 start/stop 数据源。
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Optional

from core.judge import JudgeResult, judge_run
from storage.dao import Storage

LOGGER = logging.getLogger("simlab.recorder")
POLL_INTERVAL_S = 0.1


def _task_payload(task: Any) -> Optional[dict]:
    if task is None:
        return None
    return {
        "schema_version": int(getattr(task, "schema_version", 1) or 1),
        "run_prefix": str(getattr(task, "run_prefix", "") or ""),
        "count": int(getattr(task, "count", 0) or 0),
        "targets": [
            {"id": str(target.id), "kind": str(target.kind)}
            for target in (getattr(task, "targets", ()) or ())
        ],
    }


def _path_length(points) -> float:
    total = 0.0
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        total += math.hypot(x2 - x1, y2 - y1)
    return total


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


class Recorder:
    """一局实验的采集器；``finalize()`` 只能调用一次。"""

    def __init__(
        self,
        source: Any,
        *,
        run_id: str,
        run_dir: str | Path,
        storage: Storage,
        seed: Optional[int] = None,
        tasks: Optional[str] = None,
        interval_s: float = POLL_INTERVAL_S,
        threaded: bool = True,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.source = source
        self.run_id = str(run_id)
        self.run_dir = Path(run_dir)
        self.storage = storage
        self.seed = seed
        self.tasks = tasks
        self.interval_s = max(0.01, float(interval_s))
        self.threaded = bool(threaded)
        self._clock = clock

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._finalized = False
        self._result: Optional[JudgeResult] = None

        self._start_ts = float(clock())
        self._end_ts: Optional[float] = None
        self._last_tick = -1
        self._last_event_seq = 0
        self._last_snapshot: Any = None
        self._task: Any = None
        self._events: list[Any] = []
        self._events_raw: list[dict] = []
        self._status_lines: list[dict] = []
        self._path_length_m = 0.0
        self.telemetry_count = 0
        self.event_count = 0

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.storage.create_run(
            self.run_id,
            seed=self.seed,
            start_ts=self._start_ts,
            total_count=0,
            notes=self.tasks,
        )
        if self.threaded:
            self._thread = threading.Thread(
                target=self._loop, name=f"recorder-{self.run_id}", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.ingest(self.source.snapshot())
            except Exception:  # 数据源暂时不可用不应终止采集线程
                LOGGER.exception("Recorder %s 采集失败", self.run_id)
            self._stop_event.wait(self.interval_s)

    def stop(self, timeout_s: float = 10.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout_s)
        if not self._started:
            return
        try:
            self.ingest(self.source.snapshot())
        except Exception:
            LOGGER.exception("Recorder %s 收尾采集失败", self.run_id)

    # ---------------- 采集 ----------------
    def ingest(self, snapshot: Any) -> None:
        """处理一帧快照；可重入，重复帧按 tick/seq 去重。"""
        with self._lock:
            self._last_snapshot = snapshot

            status = getattr(snapshot, "status", None)
            tick = int(getattr(snapshot, "status_count", 0) or 0)
            if status is not None and tick > self._last_tick:
                self._last_tick = tick
                raw = getattr(status, "raw", None)
                if raw:
                    self._status_lines.append(dict(raw))
                self.storage.add_telemetry(
                    self.run_id,
                    tick,
                    t=self._clock(),
                    x=status.base_x,
                    y=status.base_y,
                    yaw=status.base_yaw_deg,
                    phase=status.phase or None,
                    progress=status.task_progress or None,
                    speed_lin=status.cmd_lin,
                    speed_ang=status.cmd_ang,
                    carrying=status.carrying_item,
                )
                self.telemetry_count += 1

            for event in (getattr(snapshot, "events", ()) or ()):
                seq = int(getattr(event, "seq", 0) or 0)
                if seq <= self._last_event_seq:
                    continue
                self._last_event_seq = seq
                self._events.append(event)
                data = dict(getattr(event, "data", None) or {})
                self._events_raw.append({
                    "event": str(getattr(event, "type", "")),
                    "t": getattr(event, "t", None),
                    "tick": getattr(event, "tick", None),
                    **data,
                })
                self.storage.add_event(
                    self.run_id, seq, str(getattr(event, "type", "")),
                    t=self._clock(), payload=data)
                self.event_count += 1

            task = getattr(snapshot, "task", None)
            if self._task is None and task is not None:
                self._task = task
                self.storage.add_tasks(self.run_id, [
                    {"seq": index, "item_id": target.id, "kind": target.kind}
                    for index, target in enumerate(
                        getattr(task, "targets", ()) or ())
                ])

            trajectory = getattr(snapshot, "trajectory", ()) or ()
            if trajectory:
                self._path_length_m = _path_length(trajectory)

    # ---------------- 归档与判定 ----------------
    def finalize(
        self,
        *,
        terminal_state: str,
        error: Optional[str] = None,
        stuck: bool = False,
    ) -> JudgeResult:
        """停止采集、判定、写归档与数据库；重复调用返回同一结果。"""
        self.stop()
        with self._lock:
            if self._finalized and self._result is not None:
                return self._result
            self._finalized = True

            snapshot = self._last_snapshot
            final_status = getattr(snapshot, "status", None) \
                if snapshot is not None else None
            result = judge_run(
                self._task,
                self._events,
                final_status=final_status,
                terminal_state=terminal_state,
                error=error,
                stuck=stuck,
            )
            self._result = result
            self._end_ts = float(self._clock())
            duration_s = max(0.0, self._end_ts - self._start_ts)

            try:
                self._write_archive(result, terminal_state, error, duration_s)
            except Exception:
                LOGGER.exception("Recorder %s 写归档失败", self.run_id)
            try:
                self.storage.update_run_result(
                    self.run_id,
                    outcome=result.outcome,
                    success_count=result.success_count,
                    failed_count=result.failed_count,
                    total_count=result.total_count,
                    duration_s=duration_s,
                    path_length_m=self._path_length_m,
                    end_ts=self._end_ts,
                )
                self.storage.flush()
            except Exception:
                LOGGER.exception("Recorder %s 写数据库失败", self.run_id)
            return result

    def _write_archive(
        self,
        result: JudgeResult,
        terminal_state: str,
        error: Optional[str],
        duration_s: float,
    ) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        _write_jsonl(self.run_dir / "status.jsonl", self._status_lines)
        _write_jsonl(self.run_dir / "event.jsonl", self._events_raw)
        task_payload = _task_payload(self._task)
        (self.run_dir / "tasks.json").write_text(
            json.dumps(task_payload, ensure_ascii=False, indent=2),
            encoding="utf-8")

        summary = {
            "run_id": self.run_id,
            "seed": self.seed,
            "tasks_config": self.tasks,
            "terminal_state": terminal_state,
            "error": error,
            "outcome": result.outcome,
            "success_count": result.success_count,
            "failed_count": result.failed_count,
            "total_count": result.total_count,
            "duration_s": round(duration_s, 3),
            "path_length_m": round(self._path_length_m, 3),
            "start_ts": self._start_ts,
            "end_ts": self._end_ts,
            "progress": asdict(result.progress) if result.progress else None,
            "notes": list(result.notes),
            "items": [asdict(item) for item in result.items],
        }
        (self.run_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8")

    # ---------------- 只读访问 ----------------
    @property
    def result(self) -> Optional[JudgeResult]:
        return self._result

    @property
    def task(self) -> Any:
        return self._task

    @property
    def events(self) -> list[Any]:
        return list(self._events)

    @property
    def last_snapshot(self) -> Any:
        return self._last_snapshot

    @property
    def path_length_m(self) -> float:
        return self._path_length_m

    @property
    def duration_s(self) -> float:
        """本局耗时（finalize 之后才有效，之前为 0）。"""
        if self._end_ts is None:
            return 0.0
        return max(0.0, self._end_ts - self._start_ts)

    @property
    def start_ts(self) -> float:
        return self._start_ts
