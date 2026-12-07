"""ComposeLauncher 单元测试：只验证命令拼装与结果处理，不碰 Docker。"""

from __future__ import annotations

import subprocess

import pytest

from launcher.compose import ComposeError, ComposeLauncher


class FakeRunner:
    """记录调用，返回预设结果。"""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, cmd: list[str], **kwargs):
        self.calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


def make_launcher(runner: FakeRunner, env: dict | None = None) -> ComposeLauncher:
    return ComposeLauncher(
        "simlab_test",
        compose_file="/tmp/x.yaml",
        env=env,
        runner=runner,
    )


def test_command_includes_project_and_file():
    launcher = make_launcher(FakeRunner())
    assert launcher.command("ps") == [
        "docker", "compose", "-p", "simlab_test", "-f", "/tmp/x.yaml", "ps",
    ]


def test_up_passes_services_and_env():
    runner = FakeRunner()
    launcher = make_launcher(runner, env={"SIMLAB_SEED": "7"})
    launcher.up("client")

    cmd, kwargs = runner.calls[0]
    assert cmd[-3:] == ["up", "-d", "client"]
    assert kwargs["env"]["SIMLAB_SEED"] == "7"
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True


def test_down_removes_orphans():
    runner = FakeRunner()
    make_launcher(runner).down()
    assert runner.calls[0][0][-2:] == ["down", "--remove-orphans"]


def test_failure_raises_with_stderr():
    runner = FakeRunner(returncode=1, stderr="boom")
    with pytest.raises(ComposeError) as excinfo:
        make_launcher(runner).up("server")
    assert "boom" in str(excinfo.value)


def test_logs_tolerates_failure_and_returns_stdout():
    runner = FakeRunner(returncode=1, stdout="line1\n")
    assert make_launcher(runner).logs("server", tail=10) == "line1\n"
    assert runner.calls[0][0][-3:] == ["--tail", "10", "server"]


def test_is_running_parses_service_names():
    runner = FakeRunner(stdout="client\nserver\n")
    launcher = make_launcher(runner)
    assert launcher.is_running("client") is True
    assert launcher.is_running("server") is True
    assert launcher.is_running("other") is False
