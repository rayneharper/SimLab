"""就绪探针单元测试：不依赖 ROS，只测解析与轮询逻辑。"""

from __future__ import annotations

import subprocess

from launcher.ros_probe import CliProbe, TaskSubscriptionProbe


def fake_runner(stdout: str = "", returncode: int = 0, stderr: str = ""):
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)

    return run


class SequenceProbe:
    """按顺序返回预设订阅数，用尽后返回 None。"""

    def __init__(self, counts):
        self.counts = list(counts)
        self.calls = 0
        self.closed = False

    def count(self):
        self.calls += 1
        return self.counts.pop(0) if self.counts else None

    def close(self):
        self.closed = True


def test_cli_probe_parses_subscription_count():
    probe = CliProbe(runner=fake_runner(
        "Type: std_msgs/msg/String\nPublisher count: 0\nSubscription count: 2\n"
    ))
    assert probe.count() == 2


def test_cli_probe_returns_none_on_error_exit():
    probe = CliProbe(runner=fake_runner("boom", returncode=1))
    assert probe.count() is None


def test_cli_probe_returns_none_when_unparsable():
    probe = CliProbe(runner=fake_runner("no count here"))
    assert probe.count() is None


def test_cli_probe_sets_domain_env():
    captured = {}

    def run(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, "Subscription count: 1", "")

    probe = CliProbe(domain_id=99, runner=run)
    assert probe.count() == 1
    assert captured["env"]["ROS_DOMAIN_ID"] == "99"


def test_wait_until_ready_succeeds_after_polling():
    probe = TaskSubscriptionProbe(prefer_rclpy=False)
    probe._impl = SequenceProbe([0, 0, 1])
    assert probe.wait_until_ready(timeout_s=2.0, interval_s=0.01) is True
    assert probe._impl.calls == 3


def test_wait_until_ready_times_out():
    probe = TaskSubscriptionProbe(prefer_rclpy=False)
    probe._impl = SequenceProbe([0, 0, 0])
    assert probe.wait_until_ready(timeout_s=0.1, interval_s=0.02) is False


def test_wait_until_ready_honours_abort():
    probe = TaskSubscriptionProbe(prefer_rclpy=False)
    probe._impl = SequenceProbe([1])
    assert probe.wait_until_ready(
        timeout_s=2.0, interval_s=0.01, should_abort=lambda: True
    ) is False
    assert probe._impl.calls == 0


def test_factory_falls_back_to_cli():
    probe = TaskSubscriptionProbe(prefer_rclpy=False)
    try:
        assert isinstance(probe._impl, CliProbe)
    finally:
        probe.close()
