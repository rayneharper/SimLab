"""批量冒烟：一条命令串行跑多局（Step 8）。

用法（需先 source ROS，且 xhost 已授权）：
    source /opt/ros/humble/setup.bash
    unset RMW_IMPLEMENTATION
    ROS_DOMAIN_ID=99 /usr/bin/python3 tools/batch_smoke.py \
        --seeds 11-13 --tasks product_001 --gpu 3 --display :2
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from core.batch import BatchRunner, BatchSpec, parse_seeds  # noqa: E402
from core.batch_stats import compute_stats, write_attempts_csv  # noqa: E402
from core.run_episode import run_one_episode  # noqa: E402
from core.runner import pick_free_gpu  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SimLab 批量冒烟（Step 8）")
    parser.add_argument("--seeds", required=True,
                        help="种子列表：11-13 / 11,13,15 / 11")
    parser.add_argument("--tasks", default="product_001",
                        help="订单 body 名（可逗号分隔多件），应用到每个 seed")
    parser.add_argument("--gpu", type=int, default=0, help="Server 使用的 GPU 编号")
    parser.add_argument("--auto-gpu", action="store_true",
                        help="批量前自动选空闲显存最多的 GPU（覆盖 --gpu）")
    parser.add_argument("--csv", default=None,
                        help="把尝试级明细导出为 CSV（可选路径）")
    parser.add_argument("--display", default=os.environ.get("DISPLAY", ":2"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout", type=float, default=40 * 60, help="每局 Running 超时（秒）")
    parser.add_argument("--readiness-timeout", type=float, default=180.0)
    parser.add_argument("--max-attempts", type=int, default=2,
                        help="每局最多尝试次数（含首跑，默认 2）")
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

    if args.auto_gpu:
        chosen = pick_free_gpu()
        if chosen is None:
            print("[warn] --auto-gpu 读取显存失败，沿用 --gpu", flush=True)
        else:
            args.gpu = chosen
            print(f"[batch] 自动选卡：GPU {chosen}", flush=True)

    seeds = parse_seeds(args.seeds)
    if not seeds:
        raise SystemExit("--seeds 解析为空，请给形如 11-13 / 11,13,15 的列表")
    specs = [BatchSpec(seed=s, tasks=args.tasks) for s in seeds]

    def run_one(spec: BatchSpec):
        return run_one_episode(
            seed=spec.seed,
            tasks=spec.tasks,
            gpu_device=args.gpu,
            display=args.display,
            headless=args.headless,
            run_timeout_s=args.timeout,
            readiness_timeout_s=args.readiness_timeout,
            runs_root=args.runs_root,
            db_path=args.db,
            log=lambda line: print(f"[seed {spec.seed}] {line}", flush=True),
        )

    def on_progress(record) -> None:
        r = record.result
        print(
            f"[batch] seed={record.spec.seed} attempt={record.attempt} "
            f"outcome={r.outcome} success={r.success_count}/{r.total_count} "
            f"duration={r.duration_s:.0f}s path={r.path_length_m:.2f}m",
            flush=True,
        )

    runner = BatchRunner(
        specs,
        run_one=run_one,
        max_attempts=args.max_attempts,
        on_progress=on_progress,
    )

    print(f"[batch] 计划 {len(specs)} 局：seeds={seeds} tasks={args.tasks} "
          f"gpu={args.gpu} db={args.db}", flush=True)
    t0 = time.monotonic()

    summary = runner.run()

    elapsed = time.monotonic() - t0
    print(f"\n[batch] 完成：共 {summary.total} 次尝试 / {len(specs)} 局，"
          f"耗时 {elapsed:.0f}s，{'被中断' if summary.stopped else '正常结束'}",
          flush=True)
    for record in summary.records:
        r = record.result
        print(
            f"  seed={record.spec.seed:>3} attempt={record.attempt} "
            f"outcome={r.outcome:<8} success={r.success_count}/{r.total_count} "
            f"run_id={r.run_id}",
            flush=True,
        )

    stats = compute_stats(summary)
    print("\n[batch] 统计摘要：", flush=True)
    for line in stats.summary_lines():
        print(f"  {line}", flush=True)

    if args.csv:
        exported = write_attempts_csv(summary, args.csv)
        print(f"[batch] 明细 CSV：{args.csv}（{exported} 行）", flush=True)

    return 0 if not summary.stopped else 130


if __name__ == "__main__":
    raise SystemExit(main())
