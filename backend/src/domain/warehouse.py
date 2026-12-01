"""白籽烘房仓库发料领域规则。

纯函数部分只描述规则，不触碰数据库；事务与行锁由 repository 层负责。
规则对应业务口径：

* 托盘按试跑合格的烘后重量整盘入库、整盘扣料；
* 一张领料单可跨多个批次，每个批次都配齐才整单扣料，否则整单不扣；
* 同一托盘只能被一张单占用（台账唯一约束兜底）；
* 质检撤回的批次不得再被尚未扣料的领料单使用。
"""

from dataclasses import dataclass


class WarehouseError(Exception):
    """仓库业务规则错误的基类。"""


class BatchNotFoundError(WarehouseError):
    """领料单引用了不存在的批次。"""


class BatchRecalledError(WarehouseError):
    """领料单引用了已被质检撤回的批次。"""


class StockShortError(WarehouseError):
    """某批次可用托盘的烘后重量凑不齐请领量。"""

    def __init__(self, batch_id: str, requested: int, available: int):
        super().__init__(
            f"批次 {batch_id} 库存不足：请领 {requested}g，当前可用 {available}g"
        )
        self.batch_id = batch_id
        self.requested = requested
        self.available = available


@dataclass(frozen=True)
class StockPallet:
    """可供分配的托盘快照。"""

    id: str
    batch_id: str
    code: str
    dry_weight_g: int


@dataclass(frozen=True)
class AllocationPlan:
    """单张领料单的整单分配方案：托盘 -> 所属请领行。"""

    pallet_ids: frozenset[str]
    # pallet_id -> (line_id, allocated_g)
    assignments: dict[str, tuple[str, int]]


def build_allocation_plan(
    lines: list[dict],
    available_pallets: list[StockPallet],
    recalled_batches: frozenset[str],
    known_batches: frozenset[str],
) -> AllocationPlan:
    """按行配齐整张领料单。

    ``lines`` 为 ``{"id", "batch_id", "requested_g"}`` 列表；
    ``available_pallets`` 仅包含状态为 available 的托盘（调用方已加行锁）。

    任一批次撤回、未知或凑不齐重量都抛异常，调用方据此整单拒绝、不扣任何料。
    """
    by_batch: dict[str, list[StockPallet]] = {}
    for pallet in available_pallets:
        by_batch.setdefault(pallet.batch_id, []).append(pallet)

    assignments: dict[str, tuple[str, int]] = {}
    chosen: set[str] = set()
    for line in lines:
        batch_id = line["batch_id"]
        requested = line["requested_g"]
        if batch_id in recalled_batches:
            raise BatchRecalledError(f"批次 {batch_id} 已被质检撤回，禁止发料")
        if batch_id not in known_batches:
            raise BatchNotFoundError(f"批次 {batch_id} 不存在")
        # 重量大的优先，减少动用的托盘数；同重按编号保证分配结果稳定可复算。
        candidates = sorted(
            by_batch.get(batch_id, []),
            key=lambda pallet: (-pallet.dry_weight_g, pallet.code, pallet.id),
        )
        remaining = requested
        for pallet in candidates:
            if pallet.id in chosen or remaining <= 0:
                continue
            chosen.add(pallet.id)
            assignments[pallet.id] = (line["id"], pallet.dry_weight_g)
            remaining -= pallet.dry_weight_g
        if remaining > 0:
            raise StockShortError(batch_id, requested, sum(p.dry_weight_g for p in candidates))
    return AllocationPlan(frozenset(chosen), assignments)
