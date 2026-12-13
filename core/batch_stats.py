"""批量压测结果统计（纯逻辑）。

输入 ``core.batch.BatchRunner`` 产出的记录序列（每次尝试一条 ``BatchRecord``），
输出汇聚后的 ``BatchStats``，供 CLI 摘要、GUI 批量页与实验报告 CSV 使用。

设计约束：
- 不 import ``core.batch`` / ROS / Docker / Qt，只按属性读取记录，便于纯单测；
- 同时给出「尝试级」与「按局（spec）最终结果」两种口径：
  - 尝试级：含重试，看失败类型分布（如 stuck / crashed 次数）；
  - 最终级：每个 ``(seed, tasks)`` 取最后一次尝试，算成功率与单局耗时。

局数（spec）按首次出现顺序聚合；同一 spec 的多条记录里最后一条为最终结果。
"""

from __future__ import annotations

import csv
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# 统计表/打印时的固定次序；未知 outcome 追加在后面
OUTCOME_ORDER = (
    "success", "partial", "stuck", "timeout", "crashed", "failed", "aborted",
)

ATTEMPT_COLUMNS = (
    "seed", "tasks", "attempt", "outcome", "terminal_state",
    "success_count", "failed_count", "total_count",
    "duration_s", "path_length_m", "run_id", "error",
)


@dataclass(frozen=True)
class SeedStat:
    """一个 ``(seed, tasks)`` 局的聚合（含重试）。"""

    seed: int
    tasks: str
    attempts: int
    final_outcome: str
    retried: bool
    stuck_attempts: int
    duration_s: float
    success_count: int
    total_count: int
    path_length_m: float
    run_id: str


def _result_get(result: Any, name: str, default: Any = None) -> Any:
    return getattr(result, name, default)


def _as_records(source: Any) -> list[Any]:
    """``BatchSummary``（有 ``records``）或可迭代记录都接受。"""
    if hasattr(source, "records"):
        return list(getattr(source, "records"))
    return list(source)


def _ordered_outcomes(counts: dict[str, int]) -> dict[str, int]:
    """按 ``OUTCOME_ORDER`` 排序，未知结果按名称追加。"""
    ordered: dict[str, int] = {}
    for name in OUTCOME_ORDER:
        if counts.get(name):
            ordered[name] = counts[name]
    for name in sorted(counts):
        if name not in ordered and counts[name]:
            ordered[name] = counts[name]
    return ordered


def _duration_summary(values: Iterable[float]) -> tuple[float, float, float]:
    data = [float(v) for v in values if float(v) > 0]
    if not data:
        return 0.0, 0.0, 0.0
    return min(data), float(statistics.median(data)), max(data)


@dataclass
class BatchStats:
    """一次批量的汇总统计。"""

    n_specs: int = 0
    n_attempts: int = 0
    attempt_outcomes: dict[str, int] = field(default_factory=dict)
    final_outcomes: dict[str, int] = field(default_factory=dict)
    success_rate: float = 0.0
    retried_specs: int = 0
    stuck_attempts: int = 0
    duration_min_s: float = 0.0
    duration_median_s: float = 0.0
    duration_max_s: float = 0.0
    path_median_m: float = 0.0
    seeds: tuple[SeedStat, ...] = ()

    # ---------------- 输出 ----------------
    def summary_lines(self) -> list[str]:
        """人类可读的多行摘要（CLI/日志用）。"""
        lines = [
            f"局数 {self.n_specs}，尝试 {self.n_attempts}，"
            f"成功 {self.final_outcomes.get('success', 0)}，"
            f"成功率 {self.success_rate:.1%}",
            f"最终结果：{_format_outcomes(self.final_outcomes)}",
            f"尝试结果：{_format_outcomes(self.attempt_outcomes)}",
            f"耗时(s)：min {self.duration_min_s:.0f} / "
            f"中位 {self.duration_median_s:.0f} / max {self.duration_max_s:.0f}；"
            f"路径中位 {self.path_median_m:.2f}m",
            f"重试局 {self.retried_specs}，卡死尝试 {self.stuck_attempts}",
        ]
        return lines


def _format_outcomes(counts: dict[str, int]) -> str:
    if not counts:
        return "（无）"
    return "  ".join(f"{name}={count}" for name, count in counts.items())


def compute_stats(source: Any) -> BatchStats:
    """从 ``BatchSummary`` 或记录序列计算 ``BatchStats``。"""
    records = _as_records(source)

    attempt_outcomes: dict[str, int] = {}
    stuck_attempts = 0
    # 按 spec 聚合，保留首次出现顺序
    groups: dict[tuple[int, str], list[Any]] = {}
    for record in records:
        spec = record.spec
        key = (int(getattr(spec, "seed", 0)), str(getattr(spec, "tasks", "")))
        groups.setdefault(key, []).append(record)
        outcome = str(_result_get(record.result, "outcome", "unknown"))
        attempt_outcomes[outcome] = attempt_outcomes.get(outcome, 0) + 1
        if outcome == "stuck":
            stuck_attempts += 1

    seed_stats: list[SeedStat] = []
    final_outcomes: dict[str, int] = {}
    final_durations: list[float] = []
    final_paths: list[float] = []
    retried_specs = 0
    for (seed, tasks), group in groups.items():
        last = group[-1]
        result = last.result
        outcome = str(_result_get(result, "outcome", "unknown"))
        final_outcomes[outcome] = final_outcomes.get(outcome, 0) + 1
        duration = float(_result_get(result, "duration_s", 0.0) or 0.0)
        path = float(_result_get(result, "path_length_m", 0.0) or 0.0)
        final_durations.append(duration)
        final_paths.append(path)
        stuck_in_group = sum(
            1 for rec in group
            if str(_result_get(rec.result, "outcome", "")) == "stuck")
        retried = len(group) > 1
        if retried:
            retried_specs += 1
        seed_stats.append(SeedStat(
            seed=seed,
            tasks=tasks,
            attempts=len(group),
            final_outcome=outcome,
            retried=retried,
            stuck_attempts=stuck_in_group,
            duration_s=duration,
            success_count=int(_result_get(result, "success_count", 0) or 0),
            total_count=int(_result_get(result, "total_count", 0) or 0),
            path_length_m=path,
            run_id=str(_result_get(result, "run_id", "") or ""),
        ))

    n_specs = len(seed_stats)
    durations = _duration_summary(final_durations)
    paths = [p for p in final_paths if p > 0]
    return BatchStats(
        n_specs=n_specs,
        n_attempts=len(records),
        attempt_outcomes=_ordered_outcomes(attempt_outcomes),
        final_outcomes=_ordered_outcomes(final_outcomes),
        success_rate=(
            final_outcomes.get("success", 0) / n_specs if n_specs else 0.0),
        retried_specs=retried_specs,
        stuck_attempts=stuck_attempts,
        duration_min_s=durations[0],
        duration_median_s=durations[1],
        duration_max_s=durations[2],
        path_median_m=float(statistics.median(paths)) if paths else 0.0,
        seeds=tuple(seed_stats),
    )


def attempt_rows(source: Any) -> list[dict[str, Any]]:
    """尝试级明细行（一条记录一行），供 CSV 与 GUI 表格。"""
    rows: list[dict[str, Any]] = []
    for record in _as_records(source):
        spec = record.spec
        result = record.result
        rows.append({
            "seed": int(getattr(spec, "seed", 0)),
            "tasks": str(getattr(spec, "tasks", "")),
            "attempt": int(getattr(record, "attempt", 0)),
            "outcome": str(_result_get(result, "outcome", "unknown")),
            "terminal_state": str(_result_get(result, "terminal_state", "")),
            "success_count": int(_result_get(result, "success_count", 0) or 0),
            "failed_count": int(_result_get(result, "failed_count", 0) or 0),
            "total_count": int(_result_get(result, "total_count", 0) or 0),
            "duration_s": round(
                float(_result_get(result, "duration_s", 0.0) or 0.0), 3),
            "path_length_m": round(
                float(_result_get(result, "path_length_m", 0.0) or 0.0), 3),
            "run_id": str(_result_get(result, "run_id", "") or ""),
            "error": str(_result_get(result, "error", "") or ""),
        })
    return rows


def write_attempts_csv(source: Any, path: str | Path) -> int:
    """把尝试级明细写为 CSV，返回行数。"""
    rows = attempt_rows(source)
    out = Path(path)
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=ATTEMPT_COLUMNS,
                                extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return len(rows)
