"""单局完整执行（CLI 兼容入口）。

实现已迁移到 ``core/runner.py`` 的 ``EpisodeRunner``（GUI 与 CLI 共用）：
本模块保留 ``run_one_episode()`` 阻塞式接口，供 ``tools/episode_smoke.py``
与 ``core/batch.py`` 使用，行为与 Step 8 一致。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from core.runner import (  # noqa: F401 - 兼容导出
    DEFAULT_DB_PATH,
    DEFAULT_RUNS_ROOT,
    OUTER_SLACK_S,
    READINESS_TIMEOUT_S,
    RUN_TIMEOUT_S,
    STATUS_TOPIC,
    DoneWatcher,
    EpisodeResult,
    EpisodeRunner,
)

__all__ = [
    "DEFAULT_DB_PATH", "DEFAULT_RUNS_ROOT", "DoneWatcher", "EpisodeResult",
    "EpisodeRunner", "RUN_TIMEOUT_S", "READINESS_TIMEOUT_S", "run_one_episode",
]


def run_one_episode(
    *,
    seed: int = 23,
    tasks: str = "product_001",
    gpu_device: int = 0,
    display: str = ":2",
    headless: bool = False,
    run_timeout_s: float = RUN_TIMEOUT_S,
    readiness_timeout_s: float = READINESS_TIMEOUT_S,
    runs_root: str | Path = DEFAULT_RUNS_ROOT,
    db_path: str | Path = DEFAULT_DB_PATH,
    domain_id: int = 99,
    log: Callable[[str], None] = print,
) -> EpisodeResult:
    """跑完整一局并落库；返回结构化结果。``Ctrl+C`` 不抛出，转为 interrupted。"""
    runner = EpisodeRunner(
        gpu_device=gpu_device,
        display=display,
        headless=headless,
        run_timeout_s=run_timeout_s,
        readiness_timeout_s=readiness_timeout_s,
        runs_root=runs_root,
        db_path=db_path,
        domain_id=domain_id,
        log=log,
    )
    try:
        runner.start(seed=seed, tasks=tasks)
        try:
            runner.wait(timeout_s=(
                run_timeout_s + readiness_timeout_s + OUTER_SLACK_S + 120.0))
        except KeyboardInterrupt:
            log("收到 Ctrl+C，请求中止并清理 …")
            runner.request_stop()
            # 等收尾完成；期间再收到 Ctrl+C 也继续等（避免残留容器）
            deadline = time.monotonic() + 150.0
            while not runner.wait(timeout_s=1.0):
                if time.monotonic() > deadline:
                    log("等待收尾超时，放弃等待（Episode 内部仍会兜底清理）")
                    break
        result = runner.result
        if result is None:
            raise RuntimeError("单局执行未产生结果（详见日志）")
        return result
    finally:
        runner.shutdown(stop_bridge=True)
