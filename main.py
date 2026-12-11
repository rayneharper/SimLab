#!/usr/bin/env python3
"""SimLab 入口。

用法：
    python3 main.py                      # 控制模式：界面里设 seed/订单，一键起停仿真
    python3 main.py --attach             # 连接已在运行的仿真（只观察，不编排）
    python3 main.py --fake [--speed 10]  # 离线回放 tests/fixtures

控制模式需要 ROS 环境（rclpy）与 docker：请用桌面图标或 run_simlab.sh 启动，
或先手动 source /opt/ros/humble/setup.bash 并 export ROS_DOMAIN_ID=99。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="SimLab：智慧零售仿真实验编排与观测平台")
    parser.add_argument("--fake", action="store_true",
                        help="使用 tests/fixtures 离线回放（不依赖 ROS/GPU）")
    parser.add_argument("--attach", action="store_true",
                        help="连接已在运行的仿真（只观察，不自动起停容器）")
    parser.add_argument("--fixtures", default=None,
                        help="fixtures 目录（默认 tests/fixtures）")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="回放倍速（仅 --fake，默认 1.0）")
    parser.add_argument("--domain-id",
                        default=os.environ.get("ROS_DOMAIN_ID", "99"),
                        help="ROS_DOMAIN_ID（默认 99）")
    parser.add_argument("--gpu", type=int,
                        default=int(os.environ.get("SIMLAB_GPU", "0")),
                        help="Server 使用的 GPU 编号（仅控制模式，默认 0）")
    parser.add_argument("--display",
                        default=os.environ.get("DISPLAY", ":2"),
                        help="仿真窗口使用的 DISPLAY（仅控制模式）")
    parser.add_argument("--headless", action="store_true",
                        help="无头模式（EGL，未验证；仅控制模式）")
    parser.add_argument("--xml", default=None,
                        help="Server 运行时 XML；默认自动检测 baseline/runtime")
    parser.add_argument("--db", default=str(ROOT / "simlab.db"),
                        help="Results 页使用的 SQLite 路径（默认项目根 simlab.db）")
    return parser.parse_args(argv)


def _auto_xml(args) -> str | None:
    if args.xml is not None:
        return args.xml
    from ui.scene import DEFAULT_RUNTIME_XML
    return DEFAULT_RUNTIME_XML if os.path.exists(DEFAULT_RUNTIME_XML) else None


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.fake and args.attach:
        print("--fake 与 --attach 不能同时使用", file=sys.stderr)
        return 2

    from PyQt5.QtCore import QLockFile, Qt
    from PyQt5.QtWidgets import QApplication, QMessageBox

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    app = QApplication(sys.argv[:1])

    # 单实例：多开图标会并发编排，同 domain 互相踩（Step 8b 实测）
    lock = QLockFile(os.path.join(os.path.dirname(args.db), ".simlab.lock"))
    lock.setStaleLockTime(30_000)
    if not lock.tryLock(100):
        QMessageBox.warning(
            None, "SimLab", "SimLab 已在运行中。\n如需重启，请先关闭现有窗口。")
        return 4

    from storage.dao import Storage

    try:
        storage = Storage(args.db)
    except Exception as exc:
        QMessageBox.critical(None, "SimLab", f"数据库打开失败：{exc}")
        return 3

    from ui.main_window import MainWindow

    runner = None
    source = None
    mode_label = "控制"
    try:
        if args.fake:
            from core.replay_source import DEFAULT_FIXTURES, ReplaySource
            fixtures = args.fixtures or DEFAULT_FIXTURES
            source = ReplaySource(fixtures, speed=args.speed)
            source.start()
            mode_label = "回放"
        elif args.attach:
            from core.ros_bridge import RosBridge
            source = RosBridge(domain_id=str(args.domain_id))
            source.start()
            mode_label = "实时"
        else:
            # 控制模式：桥上不预先启动，由 EpisodeRunner 在 ClientReady 后启动
            from core.runner import EpisodeRunner
            runner = EpisodeRunner(
                gpu_device=args.gpu,
                display=args.display,
                headless=args.headless,
                runs_root=ROOT / "runs",
                db_path=args.db,
                domain_id=int(args.domain_id),
            )
            source = runner.source
    except Exception as exc:
        storage.close()
        QMessageBox.critical(
            None, "SimLab",
            f"数据源启动失败：{exc}\n\n"
            "实时模式请先在终端执行 source /opt/ros/humble/setup.bash，"
            "或改用 --fake 离线回放。")
        return 2

    window = MainWindow(
        source, xml_path=_auto_xml(args), mode_label=mode_label,
        speed=(args.speed if args.fake else None),
        storage=storage, runs_root=str(ROOT / "runs"),
        runner=runner)
    window.show()
    try:
        return app.exec_()
    finally:
        if runner is not None:
            try:
                runner.shutdown(stop_bridge=True)
            except Exception:
                pass
        elif source is not None:
            try:
                source.stop()
            except Exception:
                pass
        storage.close()


if __name__ == "__main__":
    sys.exit(main())
