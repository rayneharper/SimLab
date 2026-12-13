"""BatchStats 单元测试：纯逻辑，注入构造的记录，不碰 Docker/ROS。"""

from __future__ import annotations

import csv
from pathlib import Path

from core.batch import BatchRecord, BatchSpec, BatchSummary
from core.batch_stats import (
    ATTEMPT_COLUMNS,
    attempt_rows,
    compute_stats,
    write_attempts_csv,
)
from core.run_episode import EpisodeResult


def make_result(outcome: str, *, seed: int = 11, duration_s: float = 100.0,
                path: float = 10.0, success: int | None = None,
                total: int = 1, run_id: str | None = None,
                **kwargs) -> EpisodeResult:
    defaults = dict(
        run_id=run_id or f"run_{seed}_{outcome}",
        run_dir=Path(f"/tmp/runs/run_{seed}"),
        seed=seed,
        tasks="product_001",
        terminal_state="Archived" if outcome in ("success", "partial") else "Failed",
        error=None,
        outcome=outcome,
        success_count=(
            (1 if outcome == "success" else 0) if success is None else success),
        failed_count=0,
        total_count=total,
        duration_s=duration_s,
        path_length_m=path,
        notes=[],
        items=[],
        interrupted=(outcome == "aborted"),
    )
    defaults.update(kwargs)
    return EpisodeResult(**defaults)


def rec(seed: int, attempt: int, result: EpisodeResult,
        tasks: str = "product_001") -> BatchRecord:
    return BatchRecord(spec=BatchSpec(seed=seed, tasks=tasks),
                       attempt=attempt, result=result)


def test_empty_records():
    stats = compute_stats([])
    assert stats.n_specs == 0
    assert stats.n_attempts == 0
    assert stats.success_rate == 0.0
    assert stats.final_outcomes == {}
    assert stats.seeds == ()


def test_single_success():
    stats = compute_stats([rec(11, 1, make_result("success"))])
    assert stats.n_specs == 1
    assert stats.n_attempts == 1
    assert stats.final_outcomes == {"success": 1}
    assert stats.attempt_outcomes == {"success": 1}
    assert stats.success_rate == 1.0
    assert stats.retried_specs == 0
    assert stats.stuck_attempts == 0
    assert stats.seeds[0].attempts == 1
    assert stats.seeds[0].final_outcome == "success"
    assert stats.seeds[0].retried is False


def test_retry_crashed_then_success():
    stats = compute_stats([
        rec(11, 1, make_result("crashed")),
        rec(11, 2, make_result("success")),
    ])
    assert stats.n_specs == 1
    assert stats.n_attempts == 2
    # 尝试级含失败，最终级只看最后一次
    assert stats.attempt_outcomes == {"crashed": 1, "success": 1}
    assert stats.final_outcomes == {"success": 1}
    assert stats.success_rate == 1.0
    assert stats.retried_specs == 1
    assert stats.seeds[0].attempts == 2
    assert stats.seeds[0].retried is True


def test_stuck_attempts_counted():
    stats = compute_stats([
        rec(12, 1, make_result("stuck")),
        rec(12, 2, make_result("success")),
    ])
    assert stats.stuck_attempts == 1
    assert stats.attempt_outcomes["stuck"] == 1
    assert stats.seeds[0].stuck_attempts == 1
    assert stats.final_outcomes == {"success": 1}


def test_two_specs_mixed_success_rate():
    stats = compute_stats([
        rec(11, 1, make_result("success")),
        rec(12, 1, make_result("partial")),
    ])
    assert stats.n_specs == 2
    assert stats.success_rate == 0.5
    assert stats.final_outcomes == {"success": 1, "partial": 1}


def test_final_is_last_attempt_and_preserves_first_seen_order():
    stats = compute_stats([
        rec(20, 1, make_result("timeout")),
        rec(20, 2, make_result("success")),
        rec(10, 1, make_result("success")),
    ])
    # 首次出现顺序：20 在前
    assert [s.seed for s in stats.seeds] == [20, 10]
    assert stats.seeds[0].final_outcome == "success"
    assert stats.seeds[0].attempts == 2


def test_accepts_batch_summary_object():
    summary = BatchSummary(records=[rec(11, 1, make_result("success"))])
    stats = compute_stats(summary)
    assert stats.n_specs == 1
    assert stats.final_outcomes == {"success": 1}


def test_duration_and_path_summary():
    stats = compute_stats([
        rec(11, 1, make_result("success", duration_s=100.0, path=10.0)),
        rec(12, 1, make_result("success", duration_s=200.0, path=20.0)),
        rec(13, 1, make_result("success", duration_s=0.0, path=0.0)),
    ])
    # 耗时为 0 的记录不参与 min/median/max
    assert stats.duration_min_s == 100.0
    assert stats.duration_max_s == 200.0
    assert stats.duration_median_s == 150.0
    # 路径中位只在 >0 里算（10, 20）
    assert stats.path_median_m == 15.0


def test_attempt_rows_shape():
    rows = attempt_rows([
        rec(11, 1, make_result("crashed")),
        rec(11, 2, make_result("success")),
    ])
    assert len(rows) == 2
    assert set(rows[0]) == set(ATTEMPT_COLUMNS)
    assert rows[0]["seed"] == 11
    assert rows[0]["attempt"] == 1
    assert rows[0]["outcome"] == "crashed"
    assert rows[1]["outcome"] == "success"


def test_write_attempts_csv(tmp_path):
    records = [
        rec(11, 1, make_result("stuck")),
        rec(11, 2, make_result("success")),
    ]
    out = tmp_path / "sub" / "batch.csv"
    n = write_attempts_csv(records, out)
    assert n == 2
    assert out.exists()
    with out.open(encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames) == ATTEMPT_COLUMNS
        rows = list(reader)
    assert len(rows) == 2
    assert rows[0]["outcome"] == "stuck"
    assert rows[1]["outcome"] == "success"


def test_summary_lines_content():
    stats = compute_stats([
        rec(11, 1, make_result("success")),
        rec(12, 1, make_result("partial")),
    ])
    text = "\n".join(stats.summary_lines())
    assert "局数 2" in text
    assert "成功率 50.0%" in text
    assert "success=1" in text
    assert "partial=1" in text


def test_unknown_outcome_appended_after_known():
    stats = compute_stats([
        rec(11, 1, make_result("weird")),
        rec(12, 1, make_result("success")),
    ])
    # 已知结果在前，未知结果按名称追加在后
    assert list(stats.attempt_outcomes) == ["success", "weird"]
