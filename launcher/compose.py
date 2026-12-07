"""docker compose 子进程封装。

只负责把 `docker compose -p <project> -f <file> ...` 拼装并执行，
不引入 Docker SDK。每局实验对应一个唯一 project，由 episode 状态机驱动。
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Callable, Mapping

LOGGER = logging.getLogger("simlab.launcher.compose")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COMPOSE_FILE = PROJECT_ROOT / "compose.yaml"


class ComposeError(RuntimeError):
    """docker compose 命令以非零状态退出。"""


class ComposeLauncher:
    """封装一局实验对应的 compose project。"""

    def __init__(
        self,
        project: str,
        compose_file: str | Path = DEFAULT_COMPOSE_FILE,
        env: Mapping[str, str] | None = None,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        timeout_s: float = 120.0,
    ) -> None:
        self.project = str(project)
        self.compose_file = Path(compose_file)
        self.env = {**os.environ, **dict(env or {})}
        self._runner = runner
        self.timeout_s = float(timeout_s)

    # ---------------- 命令执行 ----------------
    def command(self, *args: str) -> list[str]:
        """返回完整命令，便于测试与日志。"""
        return [
            "docker", "compose",
            "-p", self.project,
            "-f", str(self.compose_file),
            *args,
        ]

    def run(
        self,
        *args: str,
        check: bool = True,
        timeout_s: float | None = None,
    ) -> subprocess.CompletedProcess:
        cmd = self.command(*args)
        LOGGER.debug("compose: %s", " ".join(cmd))
        result = self._runner(
            cmd,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout_s or self.timeout_s,
        )
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise ComposeError(
                f"docker compose {' '.join(args)} 失败 "
                f"(exit={result.returncode}): {detail[-2000:]}"
            )
        return result

    # ---------------- 生命周期 ----------------
    def up(self, *services: str) -> None:
        """`up -d` 指定服务；服务名可变长或为空。"""
        self.run("up", "-d", *services)

    def down(self) -> None:
        """停止并移除本 project 的所有容器，保留命名卷。"""
        self.run("down", "--remove-orphans")

    def logs(self, *services: str, tail: int = 500) -> str:
        """抓取日志文本；失败时返回已有输出而不是抛异常。"""
        args = ["logs", "--no-color", "--timestamps"]
        if tail:
            args += ["--tail", str(tail)]
        args += list(services)
        result = self.run(*args, check=False)
        return result.stdout or ""

    def is_running(self, service: str) -> bool:
        """服务当前是否处于 running 状态。"""
        result = self.run("ps", "--status", "running", "--services", check=False)
        return service in (result.stdout or "").split()
