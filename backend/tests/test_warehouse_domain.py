"""domain.warehouse 纯规则单测（不依赖数据库）。"""

import pytest

from src.domain.warehouse import (
    BatchNotFoundError,
    BatchRecalledError,
    StockPallet,
    StockShortError,
    build_allocation_plan,
)


def _lines(*pairs):
    return [
        {"id": f"L{i}", "batch_id": batch, "requested_g": grams}
        for i, (batch, grams) in enumerate(pairs, start=1)
    ]


def _pallets(*rows):
    return [StockPallet(pid, batch, code, grams) for pid, batch, code, grams in rows]


def test_all_or_nothing_when_one_line_cannot_be_filled():
    lines = _lines(("B1", 100), ("B2", 999))
    pallets = _pallets(
        ("p1", "B1", "A1", 500),
        ("p2", "B2", "B1", 400),
    )
    with pytest.raises(StockShortError) as info:
        build_allocation_plan(lines, pallets, frozenset(), frozenset({"B1", "B2"}))
    assert info.value.batch_id == "B2"
    assert info.value.requested == 999 and info.value.available == 400


def test_recalled_batch_is_rejected_before_stock_check():
    lines = _lines(("BR", 10))
    pallets = _pallets(("p1", "BR", "R1", 1000))
    with pytest.raises(BatchRecalledError):
        build_allocation_plan(lines, pallets, frozenset({"BR"}), frozenset({"BR"}))


def test_unknown_batch_is_rejected():
    with pytest.raises(BatchNotFoundError):
        build_allocation_plan(_lines(("GHOST", 1)), [], frozenset(), frozenset())


def test_plan_prefers_heavier_pallets_and_covers_every_line():
    lines = _lines(("B1", 600), ("B2", 100))
    pallets = _pallets(
        ("p1", "B1", "A1", 500),
        ("p2", "B1", "A2", 400),
        ("p3", "B2", "B1", 300),
    )
    plan = build_allocation_plan(lines, pallets, frozenset(), frozenset({"B1", "B2"}))
    # 600g 需求用最重的 500 + 400 两个盘配齐；B2 用 300 的盘。
    assert plan.pallet_ids == frozenset({"p1", "p2", "p3"})
    assert plan.assignments["p1"] == ("L1", 500)
    assert plan.assignments["p2"] == ("L1", 400)
    assert plan.assignments["p3"] == ("L2", 300)


def test_exact_weight_match_uses_single_pallet():
    lines = _lines(("B1", 500))
    pallets = _pallets(("p1", "B1", "A1", 500), ("p2", "B1", "A2", 600))
    plan = build_allocation_plan(lines, pallets, frozenset(), frozenset({"B1"}))
    # 同批按重量优先，600 的盘先命中即可满足，结果确定且只用一个盘。
    assert plan.pallet_ids == frozenset({"p2"})
