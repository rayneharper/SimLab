"""Fixtures 回放数据源（`main.py --fake`）。

按采集时长逐条推进 `/diag/status` 与 `/diag/event`，产出与
`RosBridge.snapshot()` **同构**的 `Snapshot`，让 Live 页、判定器与 CLI
可以在没有 ROS / 仿真 / GPU 的环境下离线开发与单测。

时序说明：
- status 按样本平均频率推进（1340 条 / 312.63s ≈ 4.29Hz），`speed` 可倍速；
- fixtures 里的原始事件**不带时间戳**，这里按事件顺序在 status 时间轴上
  均匀插入作为近似；真实模式下事件时序来自实时话题，不受影响。
"""

from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path
from typing import Callable, Optional

from core.ros_bridge import (
    EventRecord,
    GlobalMapInfo,
    Snapshot,
    StatusView,
    TaskInfo,
    append_trajectory,
    parse_event,
    parse_global_map,
    parse_status,
    parse_task,
)

DEFAULT_FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
FALLBACK_STATUS_HZ = 5.0
EVENT_BUFFER = 2000


class ReplaySource:
    """读取 `tests/fixtures/` 的离线数据源，接口与 `RosBridge` 对齐。"""

    is_replay = True
    is_live = False

    def __init__(
        self,
        fixtures_dir: str | Path = DEFAULT_FIXTURES,
        speed: float = 1.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        if speed <= 0:
            raise ValueError("speed must be > 0")
        self.fixtures_dir = Path(fixtures_dir)
        self.speed = float(speed)
        self._now = now_fn

        self._statuses: list[StatusView] = []
        self._pending_events: list[dict] = []
        self._task: Optional[TaskInfo] = None
        self._global_map: Optional[GlobalMapInfo] = None
        self._error_count = 0
        self._last_error: Optional[str] = None

        self._load_fixtures()
        self.status_total = len(self._statuses)
        self.event_total = len(self._pending_events)
        self.duration_s = self._load_duration()
        self.status_rate_hz = (
            self.status_total / self.duration_s
            if self.duration_s > 0 and self.status_total > 0
            else FALLBACK_STATUS_HZ
        )

        self._t0: Optional[float] = None
        self._started = False
        self._status_index = 0
        self._event_index = 0
        self._event_seq = 0
        self._events: deque[EventRecord] = deque(maxlen=EVENT_BUFFER)
        self._trajectory: tuple[tuple[float, float], ...] = ()

    # ---------------- 加载 ----------------
    def _load_fixtures(self) -> None:
        for line in self._read_jsonl("status.jsonl"):
            try:
                self._statuses.append(parse_status(line))
            except Exception as exc:
                self._record_error("status", exc)
        for line in self._read_jsonl("event.jsonl"):
            try:
                self._pending_events.append(parse_event(line))
            except Exception as exc:
                self._record_error("event", exc)

        task_lines = self._read_jsonl("task.jsonl")
        if task_lines:
            try:
                self._task = parse_task(task_lines[0])
            except Exception as exc:
                self._record_error("task", exc)

        gmap_lines = self._read_jsonl("global_map.jsonl")
        if gmap_lines:
            try:
                self._global_map = parse_global_map(gmap_lines[0])
            except Exception as exc:
                self._record_error("global_map", exc)

    def _read_jsonl(self, name: str) -> list[str]:
        path = self.fixtures_dir / name
        if not path.exists():
            return []
        return [line for line in path.read_text(
            encoding="utf-8").splitlines() if line.strip()]

    def _load_duration(self) -> float:
        path = self.fixtures_dir / "MANIFEST.json"
        if path.exists():
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
                duration = float(manifest.get("duration_s", 0.0))
                if duration > 0:
                    return duration
            except Exception as exc:
                self._record_error("manifest", exc)
        if self.status_total:
            return self.status_total / FALLBACK_STATUS_HZ
        return 0.0

    def _record_error(self, where: str, exc: Exception) -> None:
        self._error_count += 1
        self._last_error = f"{where}: {exc!r}"

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._started:
            return
        self._t0 = self._now()
        self._started = True

    def stop(self) -> None:
        self._started = False

    # ---------------- 推进 ----------------
    def _elapsed(self, now: float) -> float:
        if self._t0 is None:
            return 0.0
        return max(0.0, (now - self._t0) * self.speed)

    def _advance(self, now: float) -> None:
        if not self._started or self._t0 is None:
            return
        elapsed = self._elapsed(now)

        if self.status_total:
            target = min(self.status_total,
                         1 + int(elapsed * self.status_rate_hz))
        else:
            target = 0
        while self._status_index < target:
            view = self._statuses[self._status_index]
            self._trajectory = append_trajectory(
                self._trajectory, view.base_x, view.base_y)
            self._status_index += 1

        if self.status_total:
            target_events = self._status_index * self.event_total // self.status_total
        else:
            target_events = 0
        while self._event_index < target_events:
            parsed = self._pending_events[self._event_index]
            self._event_index += 1
            self._event_seq += 1
            self._events.append(EventRecord(
                seq=self._event_seq,
                type=parsed["type"],
                t=parsed["t"],
                tick=parsed["tick"],
                data=parsed["data"],
                rx_mono=now,
            ))

    # ---------------- 读取 ----------------
    @property
    def sim_time_s(self) -> float:
        elapsed = self._elapsed(self._now())
        if self.duration_s > 0:
            return min(self.duration_s, elapsed)
        return elapsed

    @property
    def progress(self) -> float:
        if self.duration_s <= 0:
            return 0.0
        return min(1.0, self.sim_time_s / self.duration_s)

    @property
    def finished(self) -> bool:
        return self.status_total > 0 and self._status_index >= self.status_total

    def snapshot(self) -> Snapshot:
        now = self._now()
        self._advance(now)

        status = (self._statuses[self._status_index - 1]
                  if self._status_index else None)
        elapsed = self._elapsed(now)
        last_age = None
        if status is not None:
            status_time = (self._status_index - 1) / self.status_rate_hz
            last_age = max(0.0, elapsed - status_time)

        return Snapshot(
            connected=self._started and status is not None,
            waiting_task=self._task is None,
            has_status_ever=status is not None,
            last_status_age=last_age,
            status=status,
            task=self._task,
            global_map=self._global_map,
            events=tuple(self._events),
            trajectory=self._trajectory,
            scan_points=(),
            joints={},
            status_count=self._status_index,
            event_count=self._event_seq,
            error_count=self._error_count,
            last_error=self._last_error,
        )
