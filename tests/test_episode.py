"""Episode 状态机单元测试：假 launcher / 探针，不碰 Docker 与 ROS。"""

from __future__ import annotations

import json
import time

from launcher.compose import ComposeError
from core.episode import Episode


class FakeLauncher:
    def __init__(self, fail_on=(), server_running=True, server_dies_after=None):
        self.up_calls: list[tuple[str, ...]] = []
        self.down_calls = 0
        self.running: set[str] = set()
        self.fail_on = set(fail_on)
        self.server_running = server_running
        self.server_dies_after = server_dies_after
        self.server_checks = 0

    def up(self, *services: str) -> None:
        self.up_calls.append(services)
        for service in services:
            if service in self.fail_on:
                raise ComposeError(f"up {service} failed")
            self.running.add(service)

    def down(self) -> None:
        self.down_calls += 1
        self.running.clear()

    def logs(self, *services: str, tail: int = 500) -> str:
        return "".join(f"[{service}] log line\n" for service in services)

    def is_running(self, service: str) -> bool:
        if service == "server":
            self.server_checks += 1
            if not self.server_running:
                return False
            if (
                self.server_dies_after is not None
                and self.server_checks > self.server_dies_after
            ):
                return False
        return service in self.running


class FakeProbe:
    def __init__(self, ready: bool = True) -> None:
        self.ready = ready
        self.closed = False
        self.calls: list[tuple[float, float]] = []

    def wait_until_ready(self, timeout_s, interval_s=0.5, should_abort=None):
        self.calls.append((timeout_s, interval_s))
        if should_abort is not None and should_abort():
            return False
        return self.ready

    def close(self) -> None:
        self.closed = True


def make_episode(tmp_path, launcher, probe, **kwargs) -> Episode:
    return Episode(
        runs_root=tmp_path,
        poll_interval_s=0.01,
        launcher_factory=lambda project, env: launcher,
        probe_factory=lambda: probe,
        **kwargs,
    )


def wait_for_state(episode: Episode, state: str, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if episode.state == state:
            return True
        time.sleep(0.005)
    return False


def test_happy_path_archives_and_cleans_up(tmp_path):
    launcher = FakeLauncher()
    probe = FakeProbe(ready=True)
    episode = make_episode(
        tmp_path, launcher, probe, finish_condition=lambda: True
    )

    episode.start()
    assert episode.wait_terminal(3.0)

    status = episode.status()
    assert status.state == "Archived"
    states = [state for _, state in status.transitions]
    assert states == [
        "Starting", "ClientReady", "ServerStarting",
        "Running", "Finishing", "Archived",
    ]
    assert ("client",) in launcher.up_calls
    assert ("server",) in launcher.up_calls
    assert launcher.down_calls == 1
    assert probe.closed is True

    run_dir = tmp_path / episode.run_id
    assert (run_dir / "client.log").exists()
    assert (run_dir / "server.log").exists()
    payload = json.loads((run_dir / "episode.json").read_text(encoding="utf-8"))
    assert payload["final_state"] == "Archived"
    assert payload["config"]["seed"] == 23


def test_readiness_timeout_fails_without_starting_server(tmp_path):
    launcher = FakeLauncher()
    probe = FakeProbe(ready=False)
    episode = make_episode(
        tmp_path, launcher, probe, readiness_timeout_s=0.1
    )

    episode.start()
    assert episode.wait_terminal(3.0)

    status = episode.status()
    assert status.state == "Failed"
    assert "readiness" in (status.error or "")
    assert ("server",) not in launcher.up_calls
    assert launcher.down_calls == 1
    assert probe.closed is True


def test_server_crash_detected_in_running(tmp_path):
    launcher = FakeLauncher(server_dies_after=1)
    probe = FakeProbe(ready=True)
    episode = make_episode(tmp_path, launcher, probe)

    episode.start()
    assert episode.wait_terminal(3.0)

    status = episode.status()
    assert status.state == "Failed"
    assert "server exited" in (status.error or "")
    assert launcher.down_calls == 1


def test_user_stop_aborts_and_cleans_up(tmp_path):
    launcher = FakeLauncher()
    probe = FakeProbe(ready=True)
    episode = make_episode(tmp_path, launcher, probe, run_timeout_s=30.0)

    episode.start()
    assert wait_for_state(episode, "Running")
    episode.stop(timeout_s=3.0)

    assert episode.state == "Aborted"
    assert launcher.down_calls == 1
    assert probe.closed is True


def test_cleanup_runs_even_when_server_up_fails(tmp_path):
    launcher = FakeLauncher(fail_on={"server"})
    probe = FakeProbe(ready=True)
    episode = make_episode(tmp_path, launcher, probe)

    episode.start()
    assert episode.wait_terminal(3.0)

    status = episode.status()
    assert status.state == "Failed"
    assert "up server failed" in (status.error or "")
    assert launcher.down_calls == 1
    assert probe.closed is True


def test_consecutive_episodes_get_unique_run_ids(tmp_path):
    run_ids = []
    for _ in range(2):
        launcher = FakeLauncher()
        probe = FakeProbe(ready=True)
        episode = make_episode(
            tmp_path, launcher, probe, finish_condition=lambda: True
        )
        episode.start()
        assert episode.wait_terminal(3.0)
        assert episode.state == "Archived"
        run_ids.append(episode.run_id)

    assert run_ids[0] != run_ids[1]
    for run_id in run_ids:
        assert (tmp_path / run_id / "episode.json").exists()
