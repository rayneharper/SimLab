"""编排器冒烟：一条命令跑完整一局（Step 5）。

起 Client → 等订阅就绪 → 起 Server → 监控到 `phase=done` → 判定 → 落库 → 清理。

用法（需先 source ROS，且 xhost 已授权）：
    source /opt/ros/humble/setup.bash
    unset RMW_IMPLEMENTATION
    ROS_DOMAIN_ID=99 /usr/bin/python3 tools/episode_smoke.py \
        --gpu 3 --display :2 --seed 23 --tasks product_001
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from core.run_episode import run_one_episode  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SimLab 编排器冒烟（Step 5）")
    parser.add_argument("--seed", type=int, default=23)
    parser.add_argument("--tasks", default="product_001", help="订单 body 名")
    parser.add_argument("--gpu", type=int, default=0, help="Server 使用的 GPU 编号")
    parser.add_argument("--display", default=os.environ.get("DISPLAY", ":2"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout", type=float, default=40 * 60, help="Running 超时（秒）")
    parser.add_argument("--readiness-timeout", type=float, default=180.0)
    parser.add_argument("--runs-root", default=str(PROJECT_ROOT / "runs"))
    parser.add_argument("--db", default=str(PROJECT_ROOT / "simlab.db"),
                        help="SQLite 落库路径（默认项目根 simlab.db）")
    return parser.parse_args(argv)


def preflight() -> None:
    missing = [name for name in ("docker", "ros2") if shutil.which(name) is None]
    if missing:
        raise SystemExit(f"缺少命令: {', '.join(missing)}（先 source ROS 并确认 docker 可用）")
    if not os.environ.get("ROS_DOMAIN_ID"):
        print("[warn] ROS_DOMAIN_ID 未设置，容器内部使用 99；建议 export ROS_DOMAIN_ID=99",
              flush=True)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    preflight()

    print(f"[smoke] db={args.db}", flush=True)
    result = run_one_episode(
        seed=args.seed,
        tasks=args.tasks,
        gpu_device=args.gpu,
        display=args.display,
        headless=args.headless,
        run_timeout_s=args.timeout,
        readiness_timeout_s=args.readiness_timeout,
        runs_root=args.runs_root,
        db_path=args.db,
        log=lambda line: print(f"[smoke] {line}", flush=True),
    )

    return 0 if result.terminal_state == "Archived" else 1


if __name__ == "__main__":
    raise SystemExit(main())
