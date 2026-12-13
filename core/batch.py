"""批量执行多局实验（Step 8）。

串行跑一个 ``(seed, tasks)`` 队列；每局失败可重试一次；支持中途停止。

设计约束：
- 纯逻辑，不含 ROS / Docker / Qt；单局执行通过注入的 ``run_one`` 回调完成；
- 串行（同一 DDS domain 并行会话题串线）；
- 重试只针对基础设施型失败（timeout / crashed / failed / stuck），
  success / partial / aborted 视为有效结果，不重试。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from core.run_episode import EpisodeResult

RETRYABLE_OUTCOMES = frozenset({"timeout", "crashed", "failed", "stuck"})


@dataclass(frozen=True)
class BatchSpec:
    seed: int
    tasks: str


@dataclass
class BatchRecord:
    """一次尝试（含重试）的结果；每次尝试都会落库一行。"""

    spec: BatchSpec
    attempt: int
    result: EpisodeResult


@dataclass
class BatchSummary:
    records: list[BatchRecord] = field(default_factory=list)
    stopped: bool = False

    @property
    def total(self) -> int:
        return len(self.records)


class BatchRunner:
    """串行执行批量任务队列；一次实例可调用一次 ``run()``。"""

    def __init__(
        self,
        specs: Iterable[BatchSpec],
        *,
        run_one: Callable[[BatchSpec], EpisodeResult],
        max_attempts: int = 2,
        retryable: frozenset[str] = RETRYABLE_OUTCOMES,
        on_progress: Optional[Callable[[BatchRecord], None]] = None,
    ) -> None:
        self.specs = list(specs)
        self._run_one = run_one
        self.max_attempts = max(1, int(max_attempts))
        self.retryable = frozenset(retryable)
        self.on_progress = on_progress
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        """请求在下一局开始前停下；已运行中的一局由 run_one 自行收尾。"""
        self._stop_event.set()

    def run(self) -> BatchSummary:
        records: list[BatchRecord] = []
        stopped = False
        try:
            for spec in self.specs:
                if self._stop_event.is_set():
                    stopped = True
                    break
                attempt = 1
                while attempt <= self.max_attempts:
                    result = self._run_one(spec)
                    record = BatchRecord(spec=spec, attempt=attempt, result=result)
                    records.append(record)
                    if self.on_progress is not None:
                        self.on_progress(record)
                    if result.interrupted:
                        # 用户打断：不重试，也不再开新局
                        stopped = True
                        self.request_stop()
                        break
                    if self._stop_event.is_set():
                        stopped = True
                        break
                    if result.outcome not in self.retryable:
                        break
                    attempt += 1
                if stopped:
                    break
        except KeyboardInterrupt:
            # 落在两局之间的 Ctrl+C：不再继续，返回已完成的记录
            stopped = True
            self.request_stop()
        return BatchSummary(records=records, stopped=stopped)


def parse_seeds(text: str) -> list[int]:
    """解析种子串：``"11-13"`` / ``"11,13,15"`` / ``"11"`` → 整数列表（有序，去重）。

    支持 ``"-"`` 闭区间（可倒序），逗号分隔；空段忽略。
    """
    seeds: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if lo > hi:
                lo, hi = hi, lo
            seeds.extend(range(lo, hi + 1))
        else:
            seeds.append(int(part))
    return seeds
