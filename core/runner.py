"""单局执行器（GUI / CLI 共用）。

把"跑一局"的完整链路封装成线程化、可查询、可停止的对象：

    DoneWatcher（等 phase=done） + Episode（编排） + RosBridge（ClientReady 后启动）
    + Recorder（采集/判定/落库） + Storage

- GUI：`EpisodeRunner.status()` 被 QTimer 轮询，`request_stop()` 由按钮触发；
- CLI：`run_one_episode()` 在其上阻塞等待（见 core/run_episode.py）。

关键时序（沿用 Step 6 实测结论）：
- RosBridge 必须在 ClientReady **之后**启动，否则它自己的 task 订阅会让
  就绪探针误判（实测 1.3s 提前起 Server）；
- 桥跨局复用（避免反复 rclpy.init/shutdown），本局开始前 `bridge.reset()`，
  桥已常驻时探针阈值动态取 2（Client + 桥）。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from core.episode import Episode
from core.recorder import Recorder
from core.ros_bridge import RosBridge
from core.stuck import StuckDetector
from launcher.ros_probe import TaskSubscriptionProbe
from storage.dao import Storage

LOGGER = logging.getLogger("simlab.runner")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNS_ROOT = PROJECT_ROOT / "runs"
DEFAULT_DB_PATH = PROJECT_ROOT / "simlab.db"

STATUS_TOPIC = "/diag/status"
RUN_TIMEOUT_S = 40 * 60
READINESS_TIMEOUT_S = 180.0
# 外层守门：比"单局超时 + 就绪超时"再多留的余量；超出说明内部超时没生效
OUTER_SLACK_S = 300.0
# Server 启动要加载 3DGS（实测约占 3.6GB）再加 MuJoCo 余量；低于该值时提前
# 失败并给出中文原因，避免启动 20–30 秒后只看到一个含糊的 "server exited"。
MIN_GPU_FREE_MB = 6000


def gpu_free_memory_mb(gpu: int) -> Optional[int]:
    """返回指定 GPU 当前空闲显存（MB）；nvidia-smi 不可用或编号越界返回 None。"""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    try:
        free = [int(line.strip().split()[0])
                for line in out.stdout.splitlines() if line.strip()]
    except (ValueError, IndexError):
        return None
    if 0 <= gpu < len(free):
        return free[gpu]
    return None


def pick_free_gpu(runner: Callable[..., Any] = subprocess.run) -> Optional[int]:
    """返回当前空闲显存最多的 GPU 编号；nvidia-smi 不可用/解析失败返回 None。"""
    try:
        out = runner(
            ["nvidia-smi", "--query-gpu=memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return None
    if getattr(out, "returncode", 1) != 0:
        return None
    try:
        free = [int(line.strip().split()[0])
                for line in (out.stdout or "").splitlines() if line.strip()]
    except (ValueError, IndexError):
        return None
    if not free:
        return None
    return max(range(len(free)), key=lambda index: free[index])


class DoneWatcher(threading.Thread):
    """用子进程 `ros2 topic echo --field data` 等待 phase=done。"""

    def __init__(self, topic: str = STATUS_TOPIC, domain_id: int = 99) -> None:
        super().__init__(name="done-watcher", daemon=True)
        self.topic = topic
        self.domain_id = domain_id
        self._done = threading.Event()
        self._stopped = threading.Event()
        self._proc: subprocess.Popen | None = None

    def is_done(self) -> bool:
        return self._done.is_set()

    def run(self) -> None:
        # 话题在接单前不存在；ros2 topic echo 遇到不存在的话题会直接退出，
        # 因此失败后隔几秒重试，直到话题出现或收到停止信号。
        env = {
            **os.environ,
            "ROS_DOMAIN_ID": str(self.domain_id),
            "PYTHONUNBUFFERED": "1",
        }
        warned = False
        while not self._stopped.is_set() and not self._done.is_set():
            try:
                proc = subprocess.Popen(
                    ["ros2", "topic", "echo", self.topic, "--field", "data"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    env=env,
                )
            except OSError as exc:
                print(f"[watcher] 无法启动 ros2: {exc}", flush=True)
                return
            self._proc = proc
            got_done = False
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    line = line.strip()
                    if not line or line == "---":
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if payload.get("phase") == "done":
                        self._done.set()
                        got_done = True
                        break
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if got_done or self._stopped.is_set():
                return
            if not warned:
                print(f"[watcher] 等待 {self.topic} 出现 …", flush=True)
                warned = True
            self._stopped.wait(2.0)

    def stop(self) -> None:
        self._stopped.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self.is_alive():
            self.join(timeout=5)


def remove_stale_containers(
    runner: Callable[..., Any] = subprocess.run,
    log: Callable[[str], None] = print,
) -> list[str]:
    """移除遗留的 simlab_* 容器（上次进程异常退出所致）。

    串行执行平台中，开局前仍在跑的 simlab_* 容器必定是残留：它们会以
    "旧 Client 订阅者"的身份污染就绪探针，导致 Server 抢先发布任务。
    """
    try:
        ps = runner(
            ["docker", "ps", "-aq", "--filter", "name=simlab_"],
            capture_output=True, text=True, timeout=15,
        )
        ids = (ps.stdout or "").split()
        if not ids:
            return []
        log(f"清理残留容器：{' '.join(ids)}")
        runner(["docker", "rm", "-f", *ids],
               capture_output=True, text=True, timeout=60)
        return ids
    except Exception:
        LOGGER.warning("清理残留容器失败", exc_info=True)
        return []


@dataclass
class EpisodeResult:
    """一局的最终结果（已与 judge 的具体类型解耦，方便批量统计与打印）。"""

    run_id: str
    run_dir: Path
    seed: int
    tasks: str
    terminal_state: str            # Episode 终态：Archived / Failed / Aborted
    error: Optional[str]
    outcome: str                   # judge 判定：success/partial/timeout/crashed/aborted/failed
    success_count: int
    failed_count: int
    total_count: int
    duration_s: float
    path_length_m: float
    notes: list[str] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)
    interrupted: bool = False      # True 表示被用户中断（对应 Aborted）


@dataclass(frozen=True)
class RunnerStatus:
    """GUI 轮询用的执行器快照（冻结，可跨线程传递）。"""

    running: bool
    state: str
    error: Optional[str]
    elapsed_s: float
    transitions: tuple[tuple[float, str], ...]
    result: Optional[EpisodeResult]


class EpisodeRunner:
    """串行执行单局实验；一次实例可多次 start()（每局一个新 run_id）。"""

    def __init__(
        self,
        *,
        gpu_device: int = 0,
        display: str = ":2",
        headless: bool = False,
        run_timeout_s: float = RUN_TIMEOUT_S,
        readiness_timeout_s: float = READINESS_TIMEOUT_S,
        runs_root: str | Path = DEFAULT_RUNS_ROOT,
        db_path: str | Path = DEFAULT_DB_PATH,
        domain_id: int = 99,
        bridge: Optional[RosBridge] = None,
        log: Callable[[str], None] = print,
        launcher_factory: Optional[Callable[[str, Mapping[str, str]], Any]] = None,
        probe_factory: Optional[Callable[[], Any]] = None,
        done_factory: Optional[Callable[[], Any]] = None,
        storage_factory: Optional[Callable[[], Storage]] = None,
        sleep: Callable[[float], None] = time.sleep,
        preflight: Optional[Callable[[], None]] = None,
        gpu_free_mb: Optional[Callable[[int], Optional[int]]] = None,
        on_finished: Optional[Callable[[EpisodeResult], None]] = None,
        stuck_detection: bool = True,
        stuck_min_static_s: float = 180.0,
        stuck_eps_m: float = 0.15,
        stuck_poll_s: float = 2.0,
        stuck_detector: Optional[Any] = None,
    ) -> None:
        self.gpu_device = int(gpu_device)
        self.display = str(display)
        self.headless = bool(headless)
        self.run_timeout_s = float(run_timeout_s)
        self.readiness_timeout_s = float(readiness_timeout_s)
        self.runs_root = Path(runs_root)
        self.db_path = str(db_path)
        self.domain_id = int(domain_id)
        self.log = log
        self.on_finished = on_finished
        self._sleep = sleep

        # 桥跨局复用：GUI 的 Live 页与 Recorder 读同一个实例。
        self._bridge = bridge if bridge is not None else RosBridge(
            domain_id=str(domain_id))
        # 桥已常驻（上一局起来过）时，探针阈值要算上桥自己的 task 订阅。
        self._bridge_started = bool(getattr(self._bridge, "started", False))

        self._launcher_factory = launcher_factory
        self._probe_factory = probe_factory
        self._done_factory = done_factory or (lambda: DoneWatcher(
            domain_id=self.domain_id))
        self._storage_factory = storage_factory or (lambda: Storage(self.db_path))
        self._preflight = preflight or self._default_preflight
        self._gpu_free_mb = gpu_free_mb or gpu_free_memory_mb

        # 卡死检测：默认开启；监控线程每 stuck_poll_s 读一次快照喂给判定器。
        self.stuck_detection = bool(stuck_detection)
        self._stuck_poll_s = max(0.01, float(stuck_poll_s))
        self._stuck_detector = stuck_detector or StuckDetector(
            min_static_s=stuck_min_static_s, eps_m=stuck_eps_m)
        self._stuck = False
        self._stuck_reason: Optional[str] = None
        self._stuck_thread: Optional[threading.Thread] = None
        self._stuck_stop = threading.Event()

        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._episode: Optional[Episode] = None
        self._recorder: Optional[Recorder] = None
        self._watcher: Any = None
        self._state = "Idle"
        self._error: Optional[str] = None
        self._transitions: list[tuple[float, str]] = []
        self._started_at: Optional[float] = None
        self._finished_at: Optional[float] = None
        self._result: Optional[EpisodeResult] = None
        self._terminal = threading.Event()

    # ---------------- 对外接口 ----------------
    @property
    def source(self) -> RosBridge:
        """Live 页数据源（与 Recorder 共用同一个桥实例）。"""
        return self._bridge

    @property
    def result(self) -> Optional[EpisodeResult]:
        return self._result

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self, *, seed: int, tasks: str) -> None:
        """启动一局；上一局未结束时抛 RuntimeError。"""
        with self._lock:
            if self.is_running:
                raise RuntimeError("上一局仍在运行，不能重复 start()")

            # GPU 预检：显存不足时立即失败，给出可操作的中文原因。
            free_mb = self._gpu_free_mb(self.gpu_device)
            if free_mb is not None and free_mb < MIN_GPU_FREE_MB:
                raise RuntimeError(
                    f"GPU {self.gpu_device} 显存不足：当前空闲 {free_mb} MB，"
                    f"至少需要 {MIN_GPU_FREE_MB} MB。请关闭占用该卡的进程，"
                    f"或改用其它 GPU（启动脚本支持 SIMLAB_GPU=N）后重启。")

            self._result = None
            self._error = None
            self._state = "Idle"
            self._transitions = []
            self._started_at = time.monotonic()
            self._finished_at = None
            self._terminal.clear()
            # 卡死检测：每局重开一个停止事件并清空判定器状态
            self._stuck = False
            self._stuck_reason = None
            self._stuck_stop = threading.Event()
            try:
                self._stuck_detector.reset()
            except Exception:
                LOGGER.debug("StuckDetector.reset 失败", exc_info=True)

            # 桥跨局复用：清掉上一局的残留状态与任务
            try:
                if hasattr(self._bridge, "reset"):
                    self._bridge.reset()
            except Exception:
                LOGGER.exception("RosBridge.reset 失败")

            self._watcher = self._done_factory()
            try:
                self._watcher.start()
            except Exception:
                LOGGER.debug("DoneWatcher 启动失败", exc_info=True)

            self._episode = self._make_episode(seed, tasks)
            self._thread = threading.Thread(
                target=self._thread_main,
                args=(self._episode,),
                name=f"runner-{self._episode.run_id}",
                daemon=True,
            )
            self._thread.start()

    def request_stop(self) -> None:
        """请求中止当前局（非阻塞，可在信号/按钮回调中调用）。"""
        with self._lock:
            if self._episode is not None:
                self._episode.request_stop()

    def wait(self, timeout_s: float = 60.0) -> bool:
        """等待当前局收尾（归档 + 落库完成），返回是否已结束。"""
        return self._terminal.wait(timeout_s)

    def status(self) -> RunnerStatus:
        with self._lock:
            elapsed = 0.0
            if self._started_at is not None:
                end = self._finished_at if self._finished_at is not None \
                    else time.monotonic()
                elapsed = max(0.0, end - self._started_at)
            return RunnerStatus(
                running=self.is_running,
                state=self._state,
                error=self._error,
                elapsed_s=elapsed,
                transitions=tuple(self._transitions),
                result=self._result,
            )

    def shutdown(self, *, stop_bridge: bool = True, timeout_s: float = 120.0) -> None:
        """应用退出时调用：中止在跑的局，等收尾，再关闭桥。"""
        if self.is_running:
            self.request_stop()
            self.wait(timeout_s)
        if stop_bridge:
            try:
                self._bridge.stop()
            except Exception:
                LOGGER.exception("RosBridge.stop 失败")

    # ---------------- 内部：构造与主流程 ----------------
    def _default_preflight(self) -> None:
        """开局前清场：残留容器 + DDS 图里的残留订阅者。

        有残留 Client 订阅者时，就绪探针会提前满足，Server 先于本局
        Client 订阅启动、任务丢失（Step 8b 实测：1 秒误判 ClientReady）。
        """
        self._preflight_containers()
        baseline = 1 if bool(getattr(self._bridge, "started", False)) else 0
        self._wait_clean_domain(baseline=baseline, timeout_s=20.0)

    def _preflight_containers(self) -> None:
        remove_stale_containers(log=self.log)

    def _wait_clean_domain(self, *, baseline: int, timeout_s: float) -> None:
        probe = None
        try:
            probe = TaskSubscriptionProbe(domain_id=self.domain_id)
        except Exception as exc:  # rclpy/CLI 都不可用：跳过等待
            self.log(f"清理等待跳过（探针不可用：{exc}）")
            return
        warned = False
        try:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                try:
                    count = probe.count()
                except Exception:
                    count = None
                if count is None or count <= baseline:
                    return
                if not warned:
                    self.log(f"等待残留订阅者消失（当前 {count} 个）…")
                    warned = True
                self._sleep(1.0)
            self.log("残留订阅者未完全消失，继续（就绪判据可能偏早）")
        finally:
            try:
                probe.close()
            except Exception:
                LOGGER.debug("探针关闭失败", exc_info=True)

    def _expected_subscribers(self) -> int:
        started = bool(getattr(self._bridge, "started", self._bridge_started))
        self._bridge_started = started
        return 2 if started else 1

    def _make_episode(self, seed: int, tasks: str) -> Episode:
        probe_factory = self._probe_factory
        if probe_factory is None:
            def probe_factory() -> Any:  # noqa: F811 - 动态阈值
                return TaskSubscriptionProbe(
                    domain_id=self.domain_id,
                    min_subscribers=self._expected_subscribers(),
                )
        return Episode(
            seed=seed,
            tasks=tasks,
            gpu_device=self.gpu_device,
            display=self.display,
            headless=self.headless,
            run_timeout_s=self.run_timeout_s,
            readiness_timeout_s=self.readiness_timeout_s,
            runs_root=self.runs_root,
            domain_id=self.domain_id,
            launcher_factory=self._launcher_factory,
            probe_factory=probe_factory,
            finish_condition=self._watcher.is_done,
            on_state_change=self._on_state,
            sleep=self._sleep,
        )

    def _ensure_bridge_started(self) -> None:
        if getattr(self._bridge, "started", False):
            self._bridge_started = True
            return
        try:
            self._bridge.start()
            self._bridge_started = True
            self.log("RosBridge 已启动（ClientReady 后）")
        except Exception as exc:  # rclpy 未 source 等
            self.log(f"RosBridge 启动失败：{exc}")
            LOGGER.exception("RosBridge 启动失败")

    # ---------------- 卡死监控 ----------------
    def _start_stuck_monitor(self, episode: Episode) -> None:
        if not self.stuck_detection:
            return
        stop_event = self._stuck_stop
        thread = threading.Thread(
            target=self._stuck_loop,
            args=(episode, stop_event),
            name=f"stuck-{episode.run_id}",
            daemon=True,
        )
        self._stuck_thread = thread
        thread.start()

    def _stuck_loop(self, episode: Episode, stop_event: threading.Event) -> None:
        while not stop_event.wait(self._stuck_poll_s):
            try:
                snapshot = self._bridge.snapshot()
                status = getattr(snapshot, "status", None)
                hit = self._stuck_detector.update(status, time.monotonic())
            except Exception:
                LOGGER.debug("卡死检测采样失败", exc_info=True)
                continue
            if not hit:
                continue
            phase = str(getattr(status, "phase", "") or "") \
                if status is not None else ""
            reason = f"卡死：相位 {phase or '?'} 下位置长时间未变化"
            with self._lock:
                self._stuck = True
                self._stuck_reason = reason
            self.log(reason + "，请求提前中止 …")
            try:
                episode.request_stop()
            except Exception:
                LOGGER.exception("卡死提前中止失败")
            return

    def _stop_stuck_monitor(self) -> None:
        self._stuck_stop.set()
        thread = self._stuck_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

    def _on_state(self, status: Any) -> None:
        with self._lock:
            self._state = status.state
            self._error = status.error
            self._transitions.append((time.time(), status.state))
            started = self._started_at or time.monotonic()
        elapsed = time.monotonic() - started
        suffix = f"  error={status.error}" if status.error else ""
        self.log(f"[{elapsed:7.1f}s] {status.state}{suffix}")
        if status.state == "ClientReady":
            self._ensure_bridge_started()

    def _thread_main(self, episode: Episode) -> None:
        storage = self._storage_factory()
        # 上一进程被杀后遗留在 DB 里的 running 记录，先标为 aborted
        try:
            stale = storage.mark_stale_runs_aborted()
            if stale:
                self.log(f"已将 {stale} 条遗留 running 记录标记为 aborted")
        except Exception:
            LOGGER.exception("清理遗留 running 记录失败")
        # 清场：残留容器 + 残留订阅者（此后才允许本局 Client 上桌）
        try:
            self._preflight()
        except Exception:
            LOGGER.exception("开局前清理失败（继续执行）")
        recorder = Recorder(
            self._bridge,
            run_id=episode.run_id,
            run_dir=episode.run_dir,
            storage=storage,
            seed=episode.seed,
            tasks=episode.tasks,
            interval_s=0.1,
        )
        recorder.start()
        with self._lock:
            self._recorder = recorder

        try:
            episode.start()
            self.log(
                f"run_id={episode.run_id} project={episode.project} "
                f"gpu={self.gpu_device} seed={episode.seed} "
                f"tasks={episode.tasks} display={self.display}"
            )
            self._start_stuck_monitor(episode)
            outer_timeout = (
                self.run_timeout_s + self.readiness_timeout_s + OUTER_SLACK_S)
            if not episode.wait_terminal(timeout_s=outer_timeout):
                # 外部守门触发：内部超时未生效（极少见），强制收尾，
                # 避免容器残留与同 domain 串线。
                self.log("等待收尾超时，强制停止并清理 …")
                episode.request_stop()
                if not episode.wait_terminal(timeout_s=60.0):
                    episode.force_cleanup()

            status = episode.status()
            self.log(f"final={status.state} error={status.error}")
            judgment = recorder.finalize(
                terminal_state=status.state, error=status.error,
                stuck=self._stuck)
            self.log(
                f"outcome={judgment.outcome} "
                f"success={judgment.success_count}/{judgment.total_count} "
                f"failed={judgment.failed_count} "
                f"path={recorder.path_length_m:.2f}m"
            )
            for item in judgment.items:
                detail = f"  ({'; '.join(item.detail)})" if item.detail else ""
                self.log(f"  #{item.seq} {item.kind} {item.outcome}{detail}")
            for note in judgment.notes:
                self.log(f"  note: {note}")
            self.log(f"summary={episode.run_dir / 'summary.json'}")

            result = EpisodeResult(
                run_id=episode.run_id,
                run_dir=episode.run_dir,
                seed=episode.seed,
                tasks=episode.tasks,
                terminal_state=status.state,
                error=status.error,
                outcome=judgment.outcome,
                success_count=judgment.success_count,
                failed_count=judgment.failed_count,
                total_count=judgment.total_count,
                duration_s=recorder.duration_s,
                path_length_m=recorder.path_length_m,
                notes=(
                    list(judgment.notes)
                    + ([self._stuck_reason]
                       if self._stuck and self._stuck_reason else [])),
                items=[
                    {
                        "seq": item.seq,
                        "kind": item.kind,
                        "outcome": item.outcome,
                        "detail": "; ".join(item.detail) if item.detail else "",
                    }
                    for item in judgment.items
                ],
                interrupted=(status.state == "Aborted" and not self._stuck),
            )
            with self._lock:
                self._result = result
        except Exception as exc:
            LOGGER.exception("EpisodeRunner %s 异常终止", episode.run_id)
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"
            # 尽力补齐判定与落库，避免异常局在 DB 中缺失
            try:
                status = episode.status()
                recorder.finalize(
                    terminal_state=status.state,
                    error=status.error or str(exc),
                    stuck=self._stuck)
            except Exception:
                LOGGER.exception("EpisodeRunner %s 兜底 finalize 失败",
                                 episode.run_id)
        finally:
            self._stop_stuck_monitor()
            watcher = self._watcher
            if watcher is not None:
                try:
                    watcher.stop()
                except Exception:
                    LOGGER.debug("DoneWatcher.stop 失败", exc_info=True)
            try:
                storage.close()
            except Exception:
                LOGGER.debug("Storage.close 失败", exc_info=True)
            with self._lock:
                self._finished_at = time.monotonic()
            self._terminal.set()
            if self._result is not None and self.on_finished is not None:
                try:
                    self.on_finished(self._result)
                except Exception:
                    LOGGER.exception("on_finished 回调失败")
