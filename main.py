#!/usr/bin/env python3
"""SimLab 入口。

用法：
    python3 main.py --fake [--speed 10]      # 离线回放 tests/fixtures
    python3 main.py [--domain-id 99]         # 连接正在运行的仿真（需先 source ROS）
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
    parser.add_argument("--fixtures", default=None,
                        help="fixtures 目录（默认 tests/fixtures）")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="回放倍速（仅 --fake，默认 1.0）")
    parser.add_argument("--domain-id",
                        default=os.environ.get("ROS_DOMAIN_ID", "99"),
                        help="ROS_DOMAIN_ID（仅实时模式，默认 99）")
    parser.add_argument("--xml", default=None,
                        help="Server 运行时 XML；默认自动检测 baseline/runtime")
    parser.add_argument("--db", default=str(ROOT / "simlab.db"),
                        help="Results 页使用的 SQLite 路径（默认项目根 simlab.db）")
    return parser.parse_args(argv)


def build_source(args: argparse.Namespace):
    """按参数创建数据源，返回 (source, 模式标签)。"""
    if args.fake:
        from core.replay_source import DEFAULT_FIXTURES, ReplaySource
        fixtures = args.fixtures or DEFAULT_FIXTURES
        return ReplaySource(fixtures, speed=args.speed), "回放"

    from core.ros_bridge import RosBridge
    return RosBridge(domain_id=str(args.domain_id)), "实时"


def main(argv=None) -> int:
    args = parse_args(argv)

    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication, QMessageBox

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    app = QApplication(sys.argv[:1])

    from storage.dao import Storage

    try:
        storage = Storage(args.db)
    except Exception as exc:
        QMessageBox.critical(None, "SimLab", f"数据库打开失败：{exc}")
        return 3

    source, mode = build_source(args)
    try:
        source.start()
    except Exception as exc:
        storage.close()
        QMessageBox.critical(
            None, "SimLab",
            f"数据源启动失败：{exc}\n\n"
            "实时模式请先在终端执行 source /opt/ros/humble/setup.bash，"
            "或改用 --fake 离线回放。")
        return 2

    xml_path = args.xml
    if xml_path is None:
        from ui.scene import DEFAULT_RUNTIME_XML
        xml_path = DEFAULT_RUNTIME_XML if os.path.exists(DEFAULT_RUNTIME_XML) else None

    from ui.main_window import MainWindow
    window = MainWindow(
        source, xml_path=xml_path, mode_label=mode,
        speed=(args.speed if args.fake else None),
        storage=storage, runs_root=str(ROOT / "runs"))
    window.show()
    try:
        return app.exec_()
    finally:
        source.stop()
        storage.close()


if __name__ == "__main__":
    sys.exit(main())
