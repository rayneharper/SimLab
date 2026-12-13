#!/usr/bin/env python3
"""从 Server 镜像导出「品类 ↔ body 名」目录，供订单解析使用。

Server 的 SUPERMARKET_TASKS 只认 body 名（product_001…）或品类名（kele…）：
- body 名 → 恰好 1 件；
- 品类名 → 整类 5 件。
因此 SimLab 需要一份静态映射把「可乐/kele」解析成某个具体 body。

用法（需要本机有 supermarket_sorting:server 镜像）：
    /usr/bin/python3 tools/dump_product_catalog.py
镜像更新后重跑本脚本即可刷新 data/product_catalog.json。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
IMAGE = "supermarket_sorting:server"
SOURCE_PATH = (
    "/workspace/supermarket_sorting_task/examples/supermarket_sorting/"
    "retail_competition_layout.json"
)
OUT_PATH = PROJECT_ROOT / "data" / "product_catalog.json"


def main() -> int:
    proc = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "cat", IMAGE, SOURCE_PATH],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        print(f"读取镜像失败：{proc.stderr.strip()}", file=sys.stderr)
        return 1
    layout = json.loads(proc.stdout)
    products = [
        {
            "body": slot["body"],
            "kind": slot["object_kind"],
            "shelf": slot["shelf"],
            "level": slot["level"],
            "column": slot["column"],
        }
        for slot in layout
    ]
    payload = {
        "source_image": IMAGE,
        "source_path": SOURCE_PATH,
        "products": products,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"写出 {len(products)} 件商品 -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
