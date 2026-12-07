"""单局实验编排状态机（Step 5）。

一条链路：起 Client → 等订阅就绪 → 起 Server → 监控 → 停止 → 归档 → 清理。

状态迁移：
    Idle -> Starting -> ClientReady -> ServerStarting -> Running -> Finishing
         -> Archived / Failed / Aborted

设计约束：
- 后台线程运行，UI/CLI 通过 `status()` / `stop()` 交互；
- 清理在 finally 中无条件执行（`down --remove-orphans`，不清缓存卷）；
- 本步不做判定与落库（Step 6），只归档容器日志与运行时 XML；
- launcher / 探针 / 时钟 / 轮询间隔均可注入，单测不碰 Docker 与 ROS。
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional, Protocol

from launcher.compose import ComposeLauncher
from launcher.ros_probe import TaskSubscriptionProbe

LOGGER = logging.getLogger("simlab.episode")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASELINE_ROOT = Path("/work/wuyuxuan/baseline")
RUNTIME_XML_NAME = "retail_competition_ros2_runtime.xml"

RUN_TIMEOUT_S = 40 * 60          # 1–2 件订单的默认上限
READINESS_TIMEOUT_S = 180.0      # 等 Client 订阅者出现
SERVER_START_TIMEOUT_S = 120.0   # 等 Server 容器 running
POLL_INTERVAL_S = 1.0

TERMINAL_STATES = frozenset({"Archived", "Failed", "Aborted"})


class LauncherLike(Protocol):
    def up(self, *services: str) -> None: ...
    def down(self) -> None: ...
    def logs(self, *services: str, tail: int = ...) -> str: ...
    def is_running(self, service: str) -> bool: ...


class ProbeLike(Protocol):
    def wait_until_ready(
        self,
        timeout_s: float,
        interval_s: float = ...,
        should_abort: Optional[Callable[[], bool]] = None,
    ) -> bool: ...
    def close(self) -> None: ...


@dataclass(frozen=True)
class EpisodeStatus:
    run_id: str
    project: str
    state: str
    error: Optional[str]
    transitions: tuple[tuple[float, str], ...]


class Episode:
    """一局实验的生命周期，一次实例只能 start() 一次。"""

    def __init__(
        self,
        seed: int = 23,
        tasks: str = "product_001",
        gpu_device: int = 0,
        display: str = ":2",
        headless: bool = False,
        run_timeout_s: float = RUN_TIMEOUT_S,
        readiness_timeout_s: float = READINESS_TIMEOUT_S,
        server_start_timeout_s: float = SERVER_START_TIMEOUT_S,
        poll_interval_s: float = POLL_INTERVAL_S,
        runs_root: str | Path | None = None,
        compose_file: str | Path | None = None,
        domain_id: int = 99,
        baseline_root: str | Path | None = None,
        launcher_factory: Optional[Callable[[str, Mapping[str, str]], LauncherLike]] = None,
        probe_factory: Optional[Callable[[], ProbeLike]] = None,
        finish_condition: Optional[Callable[[], bool]] = None,
        on_state_change: Optional[Callable[[EpisodeStatus], None]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.seed = int(seed)
        self.tasks = str(tasks)
        self.gpu_device = int(gpu_device)
        self.display = str(display)
        self.headless = bool(headless)
        self.run_timeout_s = float(run_timeout_s)
        self.readiness_timeout_s = float(readiness_timeout_s)
        self.server_start_timeout_s = float(server_start_timeout_s)
        self.poll_interval_s = max(0.01, float(poll_interval_s))
        self.runs_root = Path(runs_root or (PROJECT_ROOT / "runs"))
        self.compose_file = compose_file
        self.domain_id = int(domain_id)
        self.baseline_root = Path(baseline_root or BASELINE_ROOT)
        self.finish_condition = finish_condition
        self.on_state_change = on_state_change

        self._launcher_factory = launcher_factory or self._default_launcher_factory
        self._probe_factory = probe_factory or self._default_probe_factory
        self._clock = clock
        self._sleep = sleep

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        # 不用 Thread.join() 判断结束：SIGINT 打断 join 后 is_alive() 会误报，
        # 因此线程在 finally 末尾显式 set 本事件。
        self._finished = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state = "Idle"
        self._error: Optional[str] = None
        self._transitions: list[tuple[float, str]] = []
        self._launcher: Optional[LauncherLike] = None
        self._probe: Optional[ProbeLike] = None
        self._containers_started = False

        self.run_id = self._make_run_id()
        self.project = f"simlab_{self.run_id}"
        self.run_dir = self.runs_root / self.run_id

    # ---------------- 默认工厂 ----------------
    def _default_launcher_factory(
        self, project: str, env: Mapping[str, str]
    ) -> LauncherLike:
        return ComposeLauncher(
            project,
            compose_file=self.compose_file or (PROJECT_ROOT / "compose.yaml"),
            env=env,
        )

    def _default_probe_factory(self) -> ProbeLike:
        return TaskSubscriptionProbe(domain_id=self.domain_id)

    # ---------------- 对外接口 ----------------
    def start(self) -> None:
        """启动后台编排线程；重复调用抛 RuntimeError。"""
        with self._lock:
            if self._thread is not None:
                raise RuntimeError("Episode 已启动，不能重复 start()")
            self._thread = threading.Thread(
                target=self._thread_main, name=f"episode-{self.run_id}", daemon=True
            )
            self._thread.start()

    def request_stop(self) -> None:
        """只置中止标志，不等待（可在信号上下文里安全调用）。"""
        self._stop_event.set()

    def stop(self, timeout_s: float = 60.0) -> bool:
        """请求正常中止并等待收尾；返回是否已到达终态。"""
        self.request_stop()
        if self._thread is None:
            return False
        self._finished.wait(timeout_s)
        return self._finished.is_set()

    def wait_terminal(self, timeout_s: float = 60.0) -> bool:
        if self._thread is None:
            return False
        self._finished.wait(timeout_s)
        return self._finished.is_set()

    def force_cleanup(self) -> None:
        """异常兜底：直接 down 并关闭探针（compose down 幂等）。"""
        try:
            if self._launcher is not None:
                self._launcher.down()
        except Exception:
            LOGGER.exception("Episode %s 兜底清理失败", self.run_id)
        try:
            if self._probe is not None:
                self._probe.close()
        except Exception:
            LOGGER.exception("Episode %s 兜底关闭探针失败", self.run_id)

    def status(self) -> EpisodeStatus:
        with self._lock:
            return EpisodeStatus(
                run_id=self.run_id,
                project=self.project,
                state=self._state,
                error=self._error,
                transitions=tuple(self._transitions),
            )

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    # ---------------- 内部：主流程 ----------------
    def _thread_main(self) -> None:
        final_state = "Failed"
        error: Optional[str] = None
        try:
            final_state, error = self._run_flow()
        except Exception as exc:  # up 失败、探针异常等
            LOGGER.exception("Episode %s 异常终止", self.run_id)
            error = f"{type(exc).__name__}: {exc}"
            final_state = "Failed"
        finally:
            with self._lock:
                self._error = error
            try:
                if self._containers_started:
                    self._set_state("Finishing")
                    self._archive(final_state, error)
            except Exception:
                LOGGER.exception("Episode %s 归档失败", self.run_id)
            try:
                if self._launcher is not None:
                    self._launcher.down()
            except Exception:
                LOGGER.exception("Episode %s compose down 失败", self.run_id)
            try:
                if self._probe is not None:
                    self._probe.close()
            except Exception:
                LOGGER.exception("Episode %s 关闭探针失败", self.run_id)
            self._set_state(final_state)
            self._finished.set()

    def _run_flow(self) -> tuple[str, Optional[str]]:
        self._prepare_run_dir()
        self._set_state("Starting")

        self._launcher = self._launcher_factory(self.project, self._launch_env())
        self._probe = self._probe_factory()

        # 1) 先起 Client，等任务订阅者出现
        self._launcher.up("client")
        self._containers_started = True

        ready = self._probe.wait_until_ready(
            timeout_s=self.readiness_timeout_s,
            interval_s=self.poll_interval_s,
            should_abort=self._stop_event.is_set,
        )
        if self._stop_event.is_set():
            return "Aborted", None
        if not ready:
            return "Failed", "client readiness timeout"
        self._set_state("ClientReady")

        # 2) 再起 Server；容器进入 running 即视为 Running（判定留给 Step 6）
        self._set_state("ServerStarting")
        self._launcher.up("server")
        if not self._wait_server_running():
            if self._stop_event.is_set():
                return "Aborted", None
            return "Failed", "server start timeout"
        self._set_state("Running")

        # 3) 监控直到正常结束 / 用户停止 / Server 退出 / 超时
        running_started = self._clock()
        while True:
            if self._stop_event.is_set():
                return "Aborted", None
            if self.finish_condition is not None and self.finish_condition():
                return "Archived", None
            if not self._launcher.is_running("server"):
                return "Failed", "server exited"
            if self._clock() - running_started > self.run_timeout_s:
                return "Failed", "run timeout"
            self._sleep(self.poll_interval_s)

    def _wait_server_running(self) -> bool:
        deadline = self._clock() + self.server_start_timeout_s
        while self._clock() < deadline:
            if self._stop_event.is_set():
                return False
            if self._launcher is not None and self._launcher.is_running("server"):
                return True
            self._sleep(self.poll_interval_s)
        return False

    # ---------------- 内部：归档 / 状态 ----------------
    def _launch_env(self) -> dict[str, str]:
        return {
            "SIMLAB_SEED": str(self.seed),
            "SIMLAB_TASKS": self.tasks,
            "SIMLAB_GPU_DEVICE": str(self.gpu_device),
            "SIMLAB_DISPLAY": self.display,
            "SIMLAB_HEADLESS": "1" if self.headless else "0",
            "SIMLAB_MUJOCO_GL": "egl" if self.headless else "glfw",
        }

    def _prepare_run_dir(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def _make_run_id(self) -> str:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        base = f"{stamp}_{self.seed}"
        candidate = base
        index = 1
        while (self.runs_root / candidate).exists():
            index += 1
            candidate = f"{base}_{index}"
        return candidate

    def _archive(self, final_state: str, error: Optional[str]) -> None:
        """在 down 之前抓取日志与运行时 XML，再落一份 episode.json。"""
        self._prepare_run_dir()
        assert self._launcher is not None
        for service in ("client", "server"):
            try:
                text = self._launcher.logs(service, tail=0)
            except Exception:
                LOGGER.exception("抓取 %s 日志失败", service)
                text = ""
            if service == "client" and not text.strip():
                # 启动脚本把 Client 输出重定向到了挂载目录，docker logs 为空
                fallback = self.baseline_root / "logs" / "root_client.log"
                if fallback.exists():
                    try:
                        text = fallback.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        LOGGER.exception("读取 %s 失败", fallback)
            (self.run_dir / f"{service}.log").write_text(text, encoding="utf-8")

        runtime_src = self.baseline_root / "runtime" / RUNTIME_XML_NAME
        if runtime_src.exists():
            try:
                shutil.copy2(runtime_src, self.run_dir / "runtime.xml")
            except OSError:
                LOGGER.exception("复制运行时 XML 失败")

        transitions = [
            {"t": ts, "state": state} for ts, state in self._transitions
        ]
        if not transitions or transitions[-1]["state"] != final_state:
            # 终态在 down 之后才置位，归档时补进列表
            transitions.append({"t": time.time(), "state": final_state})

        payload = {
            "run_id": self.run_id,
            "project": self.project,
            "final_state": final_state,
            "error": error,
            "config": {
                "seed": self.seed,
                "tasks": self.tasks,
                "gpu_device": self.gpu_device,
                "display": self.display,
                "headless": self.headless,
            },
            "transitions": transitions,
        }
        (self.run_dir / "episode.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _set_state(self, state: str) -> None:
        with self._lock:
            if self._state == state:
                return
            self._state = state
            previous = self._transitions[-1][1] if self._transitions else "Idle"
            self._transitions.append((time.time(), state))
            snapshot = EpisodeStatus(
                run_id=self.run_id,
                project=self.project,
                state=state,
                error=self._error,
                transitions=tuple(self._transitions),
            )
        LOGGER.info("Episode %s: %s -> %s", self.run_id, previous, state)
        try:
            log_path = self.run_dir / "episode.log"
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {previous} -> {state}\n")
        except OSError:
            LOGGER.debug("写 episode.log 失败", exc_info=True)
        if self.on_state_change is not None:
            try:
                self.on_state_change(snapshot)
            except Exception:
                LOGGER.exception("状态回调失败")
