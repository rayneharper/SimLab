"""BatchRunner 单元测试：注入假 run_one，不碰 Docker 与 ROS。"""

from __future__ import annotations

from pathlib import Path

from core.batch import BatchRunner, BatchSpec, parse_seeds
from core.run_episode import EpisodeResult


def make_result(outcome: str, *, seed: int = 11, interrupted: bool = False,
                run_id: str | None = None, **kwargs) -> EpisodeResult:
    defaults = dict(
        run_id=run_id or f"run_{seed}",
        run_dir=Path(f"/tmp/runs/run_{seed}"),
        seed=seed,
        tasks="product_001",
        terminal_state="Archived" if outcome in ("success", "partial") else "Failed",
        error=None,
        outcome=outcome,
        success_count=1 if outcome == "success" else 0,
        failed_count=0,
        total_count=1,
        duration_s=100.0,
        path_length_m=10.0,
        notes=[],
        items=[],
        interrupted=interrupted,
    )
    defaults.update(kwargs)
    return EpisodeResult(**defaults)


def specs(*pairs) -> list[BatchSpec]:
    return [BatchSpec(seed=s, tasks=t) for s, t in pairs]


class FakeRunOne:
    """按脚本依次返回结果；脚本耗尽后返回 success。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[BatchSpec] = []

    def __call__(self, spec: BatchSpec) -> EpisodeResult:
        self.calls.append(spec)
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return make_result("success", seed=spec.seed)


def test_serial_order(tmp_path):
    fn = FakeRunOne([])
    runner = BatchRunner(specs((11, "a"), (12, "a"), (13, "a")), run_one=fn)
    summary = runner.run()
    assert [c.seed for c in fn.calls] == [11, 12, 13]
    assert summary.total == 3
    assert summary.stopped is False


def test_retry_once_on_crash_then_success(tmp_path):
    fn = FakeRunOne([make_result("crashed"), make_result("success")])
    runner = BatchRunner(specs((11, "a")), run_one=fn)
    summary = runner.run()
    assert summary.total == 2
    assert [r.attempt for r in summary.records] == [1, 2]
    assert [r.result.outcome for r in summary.records] == ["crashed", "success"]


def test_no_retry_on_success(tmp_path):
    fn = FakeRunOne([make_result("success")])
    runner = BatchRunner(specs((11, "a")), run_one=fn)
    summary = runner.run()
    assert summary.total == 1


def test_no_retry_on_partial(tmp_path):
    fn = FakeRunOne([make_result("partial")])
    runner = BatchRunner(specs((11, "a")), run_one=fn)
    summary = runner.run()
    assert summary.total == 1


def test_no_retry_on_aborted(tmp_path):
    fn = FakeRunOne([make_result("aborted")])
    runner = BatchRunner(specs((11, "a")), run_one=fn)
    summary = runner.run()
    assert summary.total == 1


def test_retry_exhausted_then_next_spec(tmp_path):
    # 每次尝试都 crashed，每局跑满 2 次，然后继续下一局
    fn = FakeRunOne([make_result("crashed")] * 4)
    runner = BatchRunner(specs((11, "a"), (12, "a")), run_one=fn)
    summary = runner.run()
    assert summary.total == 4
    assert [r.attempt for r in summary.records] == [1, 2, 1, 2]
    assert [r.spec.seed for r in summary.records] == [11, 11, 12, 12]


def test_interrupted_stops_batch(tmp_path):
    fn = FakeRunOne([make_result("aborted", interrupted=True)])
    runner = BatchRunner(specs((11, "a"), (12, "a")), run_one=fn)
    summary = runner.run()
    assert summary.stopped is True
    assert summary.total == 1
    assert [c.seed for c in fn.calls] == [11]  # 第 2 局未跑


def test_request_stop_between_specs(tmp_path):
    fn = FakeRunOne([make_result("success")])
    runner = BatchRunner(specs((11, "a"), (12, "a")), run_one=fn)

    def run_one(spec):
        result = fn(spec)
        runner.request_stop()
        return result

    runner._run_one = run_one
    summary = runner.run()
    assert summary.stopped is True
    assert summary.total == 1


def test_keyboard_interrupt_stops_batch(tmp_path):
    fn = FakeRunOne([make_result("success"), KeyboardInterrupt()])
    runner = BatchRunner(specs((11, "a"), (12, "a")), run_one=fn)
    summary = runner.run()
    assert summary.stopped is True
    assert summary.total == 1


def test_empty_specs(tmp_path):
    runner = BatchRunner([], run_one=FakeRunOne([]))
    summary = runner.run()
    assert summary.total == 0
    assert summary.stopped is False


def test_parse_seeds_range():
    assert parse_seeds("11-13") == [11, 12, 13]


def test_parse_seeds_list():
    assert parse_seeds("11,13,15") == [11, 13, 15]


def test_parse_seeds_reversed_range():
    assert parse_seeds("15-11") == [11, 12, 13, 14, 15]


def test_parse_seeds_single():
    assert parse_seeds("7") == [7]


def test_parse_seeds_whitespace_and_empty():
    assert parse_seeds(" 11-13 , 20 ") == [11, 12, 13, 20]


def test_retry_once_on_stuck_then_success(tmp_path):
    # 卡死是可重试的基础设施型失败：应重试一次并采用最终结果
    fn = FakeRunOne([make_result("stuck"), make_result("success")])
    runner = BatchRunner(specs((11, "a")), run_one=fn)
    summary = runner.run()
    assert summary.total == 2
    assert [r.result.outcome for r in summary.records] == ["stuck", "success"]
