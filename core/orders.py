"""订单解析：把用户输入的中文/拼音/body 名解析成「一件商品」。

Server 的 ``SUPERMARKET_TASKS`` 语义：

- 具体 body 名（``product_001`` … ``product_045``）→ 恰好 1 件；
- 品类名（``kele`` …）→ 整类 5 件。

桌面端希望「一个逗号分隔的词 = 一件商品」，所以这里把中文/拼音品类解析成
某个具体 body（同品类重复出现时依次取不同的 body），再把 body 列表交给
Server。目录来自 ``data/product_catalog.json``（由
``tools/dump_product_catalog.py`` 从 Server 镜像导出）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Mapping, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = PROJECT_ROOT / "data" / "product_catalog.json"

# 中文/常见别名 -> Server 的 object_kind（拼音）
KIND_ALIASES: dict[str, str] = {
    "三明治": "sanmingzhi",
    "盒威道": "heweidao",
    "荷味道": "heweidao",
    "合味道": "heweidao",
    "盒味道": "heweidao",
    "薯片": "shupian",
    "纸巾": "zhijin",
    "脉动": "maidong",
    "口香糖": "kouxiangtang",
    "苹果": "pingguo",
    "橙子": "chengzi",
    "可乐": "kele",
}

# 全角/中文分隔符统一成英文逗号
_SEPARATORS = str.maketrans({"：": ",", "，": ",", "；": ",", ";": ",",
                            "、": ",", "\t": ",", "\n": ","})


class OrderError(ValueError):
    """订单无法解析（未知商品、数量超限、重复 body 等）。"""


class ProductCatalog:
    """商品目录：body ↔ kind 的双向索引。"""

    def __init__(self, products: Iterable[Mapping[str, str]]) -> None:
        self.products = [dict(p) for p in products]
        self.bodies = {p["body"] for p in self.products}
        self.by_kind: dict[str, list[str]] = {}
        for product in self.products:
            self.by_kind.setdefault(product["kind"], []).append(product["body"])

    @classmethod
    def load(cls, path: str | Path = CATALOG_PATH) -> "ProductCatalog":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data["products"])

    @property
    def kinds(self) -> set[str]:
        return set(self.by_kind)


def default_catalog() -> ProductCatalog:
    return ProductCatalog.load()


def normalize_text(text: str) -> str:
    """统一分隔符并去掉空项：中文逗号/分号/顿号/换行都视作逗号。"""
    normalized = (text or "").translate(_SEPARATORS)
    return ",".join(part.strip() for part in normalized.split(",") if part.strip())


def resolve_order(
    text: str,
    catalog: Optional[ProductCatalog] = None,
) -> str:
    """把订单文本解析成逗号分隔的 body 列表，一个词对应一件商品。

    - ``可乐`` / ``kele`` / ``product_015`` 都表示一件可乐；
    - 同一品类重复出现时依次取该品类的不同 body（如 ``可乐,可乐``），
      保证是两件不同的实物；
    - 未知商品、超出品类数量、显式 body 重复都会抛 :class:`OrderError`。
    """
    if catalog is None:
        try:
            catalog = default_catalog()
        except (OSError, ValueError) as exc:
            raise OrderError(f"商品目录读取失败：{exc}") from exc

    normalized = normalize_text(text)
    tokens = normalized.split(",") if normalized else []
    if not tokens:
        raise OrderError("订单为空，请填写中文/拼音品类或 product_xxx。")

    used_bodies: set[str] = set()
    next_index: dict[str, int] = {}
    resolved: list[str] = []

    for token in tokens:
        key = token.lower()

        # 1) 直接给 body 名：一件，但不能重复（Server 会去重成一件）
        if token in catalog.bodies:
            if token in used_bodies:
                raise OrderError(f"同一件商品不能重复：{token}")
            used_bodies.add(token)
            resolved.append(token)
            continue
        if key in catalog.bodies:
            body = key
            if body in used_bodies:
                raise OrderError(f"同一件商品不能重复：{body}")
            used_bodies.add(body)
            resolved.append(body)
            continue

        # 2) 中文别名或拼音品类：取该品类下一个未使用的 body
        kind = KIND_ALIASES.get(token) or KIND_ALIASES.get(key)
        if kind is None and key in catalog.by_kind:
            kind = key
        if kind is None:
            known = "、".join(sorted(catalog.by_kind))
            aliases = "、".join(sorted(KIND_ALIASES))
            raise OrderError(
                f"未知订单项：{token}。\n"
                f"可用品类：{known}；中文：{aliases}；或直接写 product_xxx。")

        bodies = catalog.by_kind[kind]
        index = next_index.get(kind, 0)
        while index < len(bodies) and bodies[index] in used_bodies:
            index += 1
        if index >= len(bodies):
            raise OrderError(
                f"{token} 最多只有 {len(bodies)} 件，订单超出了可用数量。")
        body = bodies[index]
        next_index[kind] = index + 1
        used_bodies.add(body)
        resolved.append(body)

    return ",".join(resolved)
