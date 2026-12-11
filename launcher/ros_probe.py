"""Client 就绪探针。

判据：`/supermarket_sorting/task` 的订阅者数量 ≥ 1。
Client 的订阅是 VOLATILE，必须先看到订阅者才能启动 Server。

实现优先级：
1. rclpy（本机进程内建节点，`count_subscribers`）——最稳定；
2. `ros2 topic info -v` 输出解析——rclpy 不可用时回退。

有 SimLab GUI 同时运行时订阅数会是 2，因此只断言 ≥1，不要写死等于 1。
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from typing import Callable, Optional

LOGGER = logging.getLogger("simlab.launcher.ros_probe")

TASK_TOPIC = "/supermarket_sorting/task"
DEFAULT_DOMAIN_ID = 99
_SUB_COUNT_RE = re.compile(r"Subscription count:\s*(\d+)")


# ============================================================
# rclpy 实现
# ============================================================
class RclpyProbe:
    """进程内 rclpy 节点，直接查订阅数。"""

    def __init__(
        self,
        topic: str = TASK_TOPIC,
        domain_id: Optional[int] = None,
        node_name: str = "simlab_probe",
    ) -> None:
        # 必须在 rclpy.init() 之前设置 domain
        if domain_id is not None:
            os.environ["ROS_DOMAIN_ID"] = str(domain_id)
        if os.environ.get("RMW_IMPLEMENTATION") == "rmw_cyclonedds_cpp":
            LOGGER.warning(
                "检测到 RMW_IMPLEMENTATION=rmw_cyclonedds_cpp；宿主未安装该实现，"
                "rclpy 可能启动失败"
            )

        import rclpy  # 延迟导入：模块可在无 ROS 环境下被测试
        from rclpy.node import Node

        self.topic = topic
        # 上下文可能是进程内其他组件（如常驻的 RosBridge）创建的；
        # 只按需 init，但**绝不**在 close() 里 shutdown——否则会连带
        # 关停共享上下文，让 GUI 中跨局复用的 RosBridge 死亡
        # （Step 8b 实测：点停止后桥报 ExternalShutdownException）。
        if not rclpy.ok():
            rclpy.init()
        self._rclpy = rclpy
        self._node = Node(node_name)

    def count(self) -> Optional[int]:
        # 先处理一次发现事件，再把图里已发现的订阅者数量读出来
        self._rclpy.spin_once(self._node, timeout_sec=0.1)
        return int(self._node.count_subscribers(self.topic))

    def close(self) -> None:
        try:
            self._node.destroy_node()
        except Exception:
            # 上下文可能已被外部关闭
            LOGGER.debug("destroy_node 失败", exc_info=True)


# ============================================================
# ros2 CLI 回退实现
# ============================================================
class CliProbe:
    """解析 `ros2 topic info -v` 的输出。"""

    def __init__(
        self,
        topic: str = TASK_TOPIC,
        domain_id: Optional[int] = None,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        timeout_s: float = 10.0,
    ) -> None:
        self.topic = topic
        self.domain_id = DEFAULT_DOMAIN_ID if domain_id is None else domain_id
        self._runner = runner
        self.timeout_s = timeout_s

    def count(self) -> Optional[int]:
        env = {**os.environ, "ROS_DOMAIN_ID": str(self.domain_id)}
        try:
            result = self._runner(
                ["ros2", "topic", "info", "-v", self.topic],
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            LOGGER.warning("ros2 topic info 执行失败: %s", exc)
            return None
        if result.returncode != 0:
            LOGGER.warning("ros2 topic info 退出码 %s", result.returncode)
            return None
        match = _SUB_COUNT_RE.search(result.stdout or "")
        return int(match.group(1)) if match else None

    def close(self) -> None:
        pass


# ============================================================
# 统一入口
# ============================================================
class TaskSubscriptionProbe:
    """就绪探针的统一接口，内部自动选择 rclpy / CLI 实现。"""

    def __init__(
        self,
        topic: str = TASK_TOPIC,
        domain_id: Optional[int] = DEFAULT_DOMAIN_ID,
        node_name: str = "simlab_probe",
        prefer_rclpy: bool = True,
        min_subscribers: int = 1,
    ) -> None:
        # GUI 模式下 RosBridge 会在第一局结束后常驻，它自己也订阅 task；
        # 此时真正的"Client 就绪"判据是订阅数 ≥2（Client + 桥）。
        self.min_subscribers = max(1, int(min_subscribers))
        self._impl: Optional[object] = None
        if prefer_rclpy:
            try:
                self._impl = RclpyProbe(topic, domain_id, node_name)
            except Exception as exc:  # rclpy 缺失、初始化失败等
                LOGGER.warning("rclpy 探针不可用，回退 ros2 CLI: %s", exc)
        if self._impl is None:
            self._impl = CliProbe(topic, domain_id)

    def count(self) -> Optional[int]:
        return self._impl.count()

    def wait_until_ready(
        self,
        timeout_s: float,
        interval_s: float = 0.5,
        should_abort: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """轮询直到订阅数 ≥ min_subscribers；超时或收到中止信号返回 False。"""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if should_abort is not None and should_abort():
                return False
            count = self.count()
            if count is not None and count >= self.min_subscribers:
                return True
            time.sleep(interval_s)
        return False

    def close(self) -> None:
        if self._impl is not None:
            self._impl.close()
            self._impl = None

    def __enter__(self) -> "TaskSubscriptionProbe":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
