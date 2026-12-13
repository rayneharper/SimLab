"""订单解析单测：中文/拼音/body → 一件商品。"""

from __future__ import annotations

import pytest

from core.orders import (
    CATALOG_PATH,
    KIND_ALIASES,
    OrderError,
    ProductCatalog,
    normalize_text,
    resolve_order,
)


def test_catalog_loaded_from_image_layout():
    catalog = ProductCatalog.load()
    assert len(catalog.products) == 45
    assert len(catalog.by_kind) == 9
    assert all(len(bodies) == 5 for bodies in catalog.by_kind.values())
    assert CATALOG_PATH.exists()


def test_chinese_token_resolves_to_single_body():
    # 可乐 = kele，只取一件（Server 的品类名会展开成 5 件）
    assert resolve_order("可乐") == "product_015"
    assert resolve_order("薯片") == "product_003"
    assert resolve_order("三明治") == "product_001"
    # baseline 注释里 heweidao 写作「荷味道」，也一并支持
    assert resolve_order("荷味道") == "product_002"


def test_pinyin_kind_resolves_to_single_body():
    assert resolve_order("kele") == "product_015"
    assert resolve_order("KELE") == "product_015"
    assert resolve_order("pingguo") == "product_008"


def test_explicit_body_is_one_item_unchanged():
    assert resolve_order("product_001") == "product_001"
    assert resolve_order("PRODUCT_002") == "product_002"


def test_repeated_kind_uses_distinct_bodies():
    assert resolve_order("可乐,可乐") == "product_015,product_024"
    assert resolve_order("可乐,可乐,可乐") == (
        "product_015,product_024,product_032")


def test_explicit_body_consumed_before_kind_allocation():
    assert resolve_order("product_015,可乐") == "product_015,product_024"


def test_mixed_tokens_keep_order():
    assert resolve_order("可乐,product_001,苹果") == (
        "product_015,product_001,product_008")


def test_chinese_separators_normalized():
    assert normalize_text("可乐，薯片；苹果、橙子") == "可乐,薯片,苹果,橙子"
    assert resolve_order("可乐，薯片") == "product_015,product_003"


def test_unknown_token_raises_with_hint():
    with pytest.raises(OrderError, match="未知订单项"):
        resolve_order("不存在的商品")
    with pytest.raises(OrderError, match="未知订单项"):
        resolve_order("all")


def test_duplicate_explicit_body_rejected():
    with pytest.raises(OrderError, match="不能重复"):
        resolve_order("product_001,product_001")


def test_exceeding_kind_quantity_rejected():
    with pytest.raises(OrderError, match="最多只有 5 件"):
        resolve_order(",".join(["可乐"] * 6))


def test_empty_order_rejected():
    with pytest.raises(OrderError, match="订单为空"):
        resolve_order("  ， ")


def test_all_aliases_point_to_real_kinds():
    catalog = ProductCatalog.load()
    assert set(KIND_ALIASES.values()) <= catalog.kinds
