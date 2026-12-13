"""EpisodeRunner 单元测试：假 launcher / 探针 / 桥 / watcher，不碰 Docker 与 ROS。"""

from __future__ import annotations

import json
import time

import pytest

from core.ros_bridge import Snapshot
from core.runner import EpisodeRunner, pick_free_gpu, remove_stale_containers
from launcher.ros_probe import TaskSubscriptionProbe
from storage.dao import Storage
from ui.run_panel import normalize_tasks


class FakeLauncher:
    def __init__(self, order_log: list[str], server_running: bool = True):
        self.order_log = order_log
        self.running: set[str] = set()
        self.down_calls = 0
        self.server_running = server_running

    def up(self, *services: str) -> None:
        for service in services:
            self.order_log.append(f"up:{service}")
            self.running.add(service)

    def down(self) -> None:
        self.down_calls += 1
        self.running.clear()

    def logs(self, *services: str, tail: int = 500) -> str:
        return "".join(f"[{service}] log line\n" for service in services)

    def is_running(self, service: str) -> bool:
        if service == "server" and not self.server_running:
            return False
        return service in self.running


class FakeProbe:
    def __init__(self, ready: bool = True):
        self.ready = ready
        self.closed = False

    def wait_until_ready(self, timeout_s, interval_s=0.5, should_abort=None):
        if should_abort is not None and should_abort():
            return False
        return self.ready

    def close(self) -> None:
        self.closed = True


class FakeDoneWatcher:
    def __init__(self, done: bool):
        self.done = done
        self.stopped = False

    def is_done(self) -> bool:
        return self.done

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True


class FakeBridge:
    """最小桥：只有 runner 用到的接口。"""

    is_replay = False

    def __init__(self, order_log: list[str]):
        self.order_log = order_log
        self.started = False
        self.reset_calls = 0

    def start(self) -> None:
        self.started = True
        self.order_log.append("bridge.start")

    def stop(self) -> None:
        self.started = False

    def reset(self) -> None:
        self.reset_calls += 1

    def snapshot(self) -> Snapshot:
        return Snapshot(
            connected=False, waiting_task=False, has_status_ever=False,
            last_status_age=None, status=None, task=None, global_map=None,
            events=(), trajectory=(), scan_points=(), joints={},
            status_count=0, event_count=0, error_count=0, last_error=None,
        )


def make_runner(tmp_path, *, done: bool = True, probe_ready: bool = True,
                server_running: bool = True, order_log=None,
                gpu_free_mb=None, **runner_kwargs):
    order_log = order_log if order_log is not None else []
    launcher = FakeLauncher(order_log, server_running=server_running)
    probe = FakeProbe(ready=probe_ready)
    watcher = FakeDoneWatcher(done=done)
    bridge = FakeBridge(order_log)
    runner = EpisodeRunner(
        runs_root=tmp_path / "runs",
        db_path=tmp_path / "simlab.db",
        bridge=bridge,
        log=lambda line: None,
        launcher_factory=lambda project, env: launcher,
        probe_factory=lambda: probe,
        done_factory=lambda: watcher,
        preflight=lambda: None,  # 单测不碰 docker / DDS
        gpu_free_mb=gpu_free_mb or (lambda gpu: 1_000_000),
        **runner_kwargs,
    )
    return runner, launcher, probe, watcher, bridge, order_log


def wait_state(runner, state: str, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if runner.status().state == state:
            return True
        time.sleep(0.01)
    return False


def test_happy_path_archives_and_persists(tmp_path):
    runner, launcher, probe, watcher, bridge, _ = make_runner(tmp_path)
    try:
        runner.start(seed=23, tasks="product_001")
        assert runner.wait(5.0)
    finally:
        runner.shutdown(stop_bridge=True)

    result = runner.result
    assert result is not None
    assert result.terminal_state == "Archived"
    assert result.interrupted is False

    states = [state for _, state in runner.status().transitions]
    assert states[:4] == ["Starting", "ClientReady", "ServerStarting", "Running"]
    assert launcher.down_calls == 1
    assert probe.closed is True
    assert watcher.stopped is True

    run_dir = result.run_dir
    assert (run_dir / "episode.json").exists()
    assert (run_dir / "summary.json").exists()
    payload = json.loads((run_dir / "episode.json").read_text(encoding="utf-8"))
    assert payload["final_state"] == "Archived"

    storage = Storage(tmp_path / "simlab.db")
    try:
        rows = storage.query_runs()
    finally:
        storage.close()
    assert len(rows) == 1
    assert rows[0]["run_id"] == result.run_id
    assert rows[0]["outcome"] == result.outcome


def test_bridge_starts_only_after_client_ready(tmp_path):
    order_log: list[str] = []
    runner, *_ = make_runner(tmp_path, order_log=order_log)
    try:
        runner.start(seed=1, tasks="x")
        assert runner.wait(5.0)
    finally:
        runner.shutdown(stop_bridge=True)

    assert "bridge.start" in order_log
    assert order_log.index("up:client") < order_log.index("bridge.start")
    assert order_log.index("bridge.start") < order_log.index("up:server")


def test_request_stop_marks_aborted(tmp_path):
    runner, launcher, *_ = make_runner(tmp_path, done=False)
    try:
        runner.start(seed=23, tasks="product_001")
        assert wait_state(runner, "Running")
        status = runner.status()
        assert status.running is True
        assert status.transitions  # 运行中即可读状态

        runner.request_stop()
        assert runner.wait(10.0)
    finally:
        runner.shutdown(stop_bridge=True)

    result = runner.result
    assert result is not None
    assert result.terminal_state == "Aborted"
    assert result.outcome == "aborted"
    assert result.interrupted is True
    assert launcher.down_calls >= 1


def test_start_twice_raises(tmp_path):
    runner, *_ = make_runner(tmp_path, done=False)
    try:
        runner.start(seed=23, tasks="x")
        assert wait_state(runner, "Running")
        try:
            runner.start(seed=24, tasks="x")
        except RuntimeError:
            pass
        else:  # pragma: no cover
            raise AssertionError("running 状态下重复 start() 应抛 RuntimeError")
    finally:
        runner.request_stop()
        runner.wait(10.0)
        runner.shutdown(stop_bridge=True)


def test_start_rejects_low_gpu_memory(tmp_path):
    """GPU 显存不足时 start() 立即失败，且不启动任何容器。"""
    runner, launcher, *_ = make_runner(
        tmp_path, done=False, gpu_free_mb=lambda gpu: 900)
    with pytest.raises(RuntimeError, match="显存不足"):
        runner.start(seed=23, tasks="product_001")
    assert runner.status().running is False
    assert not any(entry.startswith("up:") for entry in launcher.order_log)


def test_start_allows_sufficient_gpu_memory(tmp_path):
    runner, *_ = make_runner(
        tmp_path, done=True, gpu_free_mb=lambda gpu: 8000)
    try:
        runner.start(seed=23, tasks="product_001")
        assert runner.wait(5.0)
    finally:
        runner.shutdown(stop_bridge=True)
    assert runner.result is not None


def test_bridge_reset_between_runs(tmp_path):
    runner, *_ = make_runner(tmp_path, done=True)
    bridge = runner._bridge
    try:
        runner.start(seed=11, tasks="x")
        assert runner.wait(5.0)
        runner.start(seed=12, tasks="x")
        assert runner.wait(5.0)
    finally:
        runner.shutdown(stop_bridge=True)
    assert bridge.reset_calls == 2


def test_probe_min_subscribers():
    """桥常驻时（订阅数=2）探针阈值应放宽到 2。"""
    probe = TaskSubscriptionProbe(prefer_rclpy=False, min_subscribers=2)

    class Impl:
        def count(self):
            return 1

        def close(self):
            pass

    probe._impl = Impl()
    assert probe.wait_until_ready(timeout_s=0.1, interval_s=0.01) is False

    probe.min_subscribers = 1
    assert probe.wait_until_ready(timeout_s=0.5, interval_s=0.01) is True
    probe.close()


def test_normalize_tasks_chinese_comma():
    assert normalize_tasks("三明治，可乐") == "三明治,可乐"
    assert normalize_tasks("  sanmingzhi ,, kouxiangtang ") == (
        "sanmingzhi,kouxiangtang")
    assert normalize_tasks("") == ""
    assert normalize_tasks("中文订单") == "中文订单"


def test_remove_stale_containers():
    calls = []

    class Proc:
        def __init__(self, stdout):
            self.stdout = stdout

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:3] == ["docker", "ps", "-aq"]:
            return Proc("c1\nc2\n")
        return Proc("")

    logs = []
    ids = remove_stale_containers(runner=fake_runner, log=logs.append)
    assert ids == ["c1", "c2"]
    assert calls[0][:3] == ["docker", "ps", "-aq"]
    assert calls[1][:4] == ["docker", "rm", "-f", "c1"]
    assert any("清理残留容器" in line for line in logs)

    calls.clear()
    ids = remove_stale_containers(
        runner=lambda cmd, **kw: (calls.append(cmd) or Proc("")), log=logs.append)
    assert ids == []
    assert calls and calls[0][:3] == ["docker", "ps", "-aq"]


def test_stale_running_rows_marked_aborted(tmp_path):
    runner, *_ = make_runner(tmp_path)
    storage = Storage(tmp_path / "simlab.db")
    try:
        storage.create_run("old_run", seed=1, start_ts=0.0)
        assert storage.get_run("old_run")["outcome"] == "running"
    finally:
        storage.close()

    try:
        runner.start(seed=23, tasks="x")
        assert runner.wait(5.0)
    finally:
        runner.shutdown(stop_bridge=True)

    storage = Storage(tmp_path / "simlab.db")
    try:
        assert storage.get_run("old_run")["outcome"] == "aborted"
        assert runner.result is not None
        assert storage.get_run(runner.result.run_id)["outcome"] != "running"
    finally:
        storage.close()


class ScriptedStuckDetector:
    """脚本化判定器：update 直接返回 True，用于验证接线。"""

    def __init__(self):
        self.reset_calls = 0
        self.updates = 0

    def reset(self) -> None:
        self.reset_calls += 1

    def update(self, status, now) -> bool:
        self.updates += 1
        return True


def test_stuck_detection_aborts_and_marks_stuck(tmp_path):
    det = ScriptedStuckDetector()
    runner, launcher, *_ = make_runner(
        tmp_path, done=False, stuck_detector=det, stuck_poll_s=0.01)
    try:
        runner.start(seed=23, tasks="product_001")
        assert runner.wait(10.0)
    finally:
        runner.shutdown(stop_bridge=True)

    result = runner.result
    assert result is not None
    assert result.outcome == "stuck"
    assert result.terminal_state == "Aborted"
    # 卡死不是用户中断：不应让批量停批
    assert result.interrupted is False
    assert det.reset_calls >= 1
    assert det.updates >= 1
    assert any("卡死" in note or "stuck" in note for note in result.notes)
    assert launcher.down_calls >= 1


def test_stuck_detection_disabled_never_samples(tmp_path):
    det = ScriptedStuckDetector()
    runner, *_ = make_runner(
        tmp_path, done=True, stuck_detection=False,
        stuck_detector=det, stuck_poll_s=0.01)
    try:
        runner.start(seed=23, tasks="product_001")
        assert runner.wait(5.0)
    finally:
        runner.shutdown(stop_bridge=True)

    assert det.updates == 0
    assert runner.result is not None
    assert runner.result.outcome != "stuck"


class _Proc:
    def __init__(self, returncode: int, stdout: str):
        self.returncode = returncode
        self.stdout = stdout


def test_pick_free_gpu_chooses_most_free():
    def fake(cmd, **kwargs):
        assert "memory.free" in " ".join(cmd)
        return _Proc(0, "1000\n9000\n3000\n")

    assert pick_free_gpu(fake) == 1


def test_pick_free_gpu_none_on_failure():
    assert pick_free_gpu(lambda *a, **k: _Proc(1, "")) is None


def test_pick_free_gpu_none_on_garbage():
    assert pick_free_gpu(lambda *a, **k: _Proc(0, "N/A\n")) is None


def test_pick_free_gpu_none_when_no_output():
    assert pick_free_gpu(lambda *a, **k: _Proc(0, "\n")) is None
