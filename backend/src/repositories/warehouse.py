"""白籽烘房仓库的持久化与事务。

所有写操作都在单个数据库事务内完成，关键选择使用 ``FOR UPDATE`` 行锁；
托盘占用由 ``wh_allocations.pallet_id`` 唯一约束兜底，保证并发领料单不会超领。
"""

import time

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, IntegrityError

from src.constants import Action, PalletStatus, RequisitionStatus
from src.database import engine
from src.domain.warehouse import (
    BatchNotFoundError,
    BatchRecalledError,
    StockPallet,
    StockShortError,
    build_allocation_plan,
)
from src.encoding import new_id, now_ms
from src.models import allocations, pallets, requisition_lines, requisitions
from src.repositories.audit import record
from src.repositories.seed import insert_if_missing

_RETRIABLE_SQLSTATE = {"40P01", "55P03"}  # deadlock_detected / lock_not_available
_LOCK_RETRIES = 5


class ConcurrencyConflict(Exception):
    """并发领料单争用同一托盘，调用方可使用相同 client_token 重试。"""


def _is_postgres(connection) -> bool:
    return connection.dialect.name == "postgresql"


def _inbound_once(batch_id: str, items: list[dict], owner: str) -> dict:
    now = now_ms()
    accepted: list[dict] = []
    duplicates: list[str] = []
    with engine.begin() as connection:
        for item in items:
            row = {
                "id": new_id(), "batch_id": batch_id, "code": item["code"],
                "dry_weight_g": item["dry_weight_g"], "status": PalletStatus.AVAILABLE,
                "owner": owner, "created_at_ms": now,
            }
            # 先查唯一自然键，再用方言级 upsert 兜底，重复编号直接跳过。
            exists = connection.execute(
                select(func.count()).select_from(pallets).where(
                    pallets.c.batch_id == batch_id, pallets.c.code == item["code"]
                )
            ).scalar_one()
            if exists:
                duplicates.append(item["code"])
                continue
            insert_if_missing(connection, pallets, row, "id")
            accepted.append(row)
        if accepted:
            record(connection, owner, Action.PALLET_INBOUND, batch_id)
    return {
        "batch_id": batch_id,
        "accepted": [
            {"pallet_id": row["id"], "code": row["code"], "dry_weight_g": row["dry_weight_g"],
             "status": row["status"]}
            for row in accepted
        ],
        "duplicates": duplicates,
        "accepted_count": len(accepted),
        "duplicate_count": len(duplicates),
    }


def inbound_pallets(batch_id: str, items: list[dict], owner: str) -> dict:
    """按试跑合格的烘后重量整盘入库；同批同编号重跑不重复入库。

    并发重跑同一编号时唯一约束会中止事务，整单重试后由自然键预检识别为重复。
    """
    attempt = 0
    while True:
        try:
            return _inbound_once(batch_id, items, owner)
        except IntegrityError as error:
            if attempt < _LOCK_RETRIES:
                attempt += 1
                time.sleep(0.02 * attempt)
                continue
            raise ConcurrencyConflict("托盘入库冲突，请稍后重试") from error


def _load_result(connection, requisition_id: str) -> dict:
    head = connection.execute(
        select(requisitions).where(requisitions.c.id == requisition_id)
    ).mappings().one()
    allocation_query = select(
        allocations.c.pallet_id, allocations.c.allocated_g,
        pallets.c.code.label("pallet_code"), pallets.c.batch_id,
    ).select_from(
        allocations.join(pallets, allocations.c.pallet_id == pallets.c.id)
    ).where(allocations.c.requisition_id == requisition_id).order_by(
        pallets.c.batch_id, pallets.c.code
    )
    allocation_rows = [dict(row) for row in connection.execute(allocation_query).mappings()]
    return {
        "requisition_id": head["id"], "client_token": head["client_token"],
        "status": head["status"], "note": head["note"],
        "failure_reason": head["failure_reason"], "created_at_ms": head["created_at_ms"],
        "allocated_at_ms": head["allocated_at_ms"], "allocations": allocation_rows,
    }


def _issue_once(connection, requisition_id: str, token: str, note: str | None,
                lines: list[dict], owner: str) -> dict:
    created = now_ms()
    connection.execute(requisitions.insert().values(
        id=requisition_id, client_token=token, owner=owner,
        status=RequisitionStatus.ALLOCATED, note=note,
        created_at_ms=created, allocated_at_ms=created,
    ))
    line_rows: list[dict] = []
    batch_ids: list[str] = []
    for line in lines:
        line_id = new_id()
        line_rows.append({
            "id": line_id, "requisition_id": requisition_id,
            "batch_id": line["batch_id"], "requested_g": line["requested_g"],
        })
        batch_ids.append(line["batch_id"])
        connection.execute(requisition_lines.insert().values(**line_rows[-1]))

    # 锁定这些批次的全部托盘（按主键排序取锁，避免并发交叉死锁）。
    pallet_query = select(pallets).where(pallets.c.batch_id.in_(batch_ids)).order_by(
        pallets.c.id
    ).with_for_update()
    locked = [dict(row) for row in connection.execute(pallet_query).mappings()]

    known_batches = {row["batch_id"] for row in locked}
    recalled_batches = {
        row["batch_id"] for row in locked if row["status"] == PalletStatus.RECALLED
    }
    available = [
        StockPallet(row["id"], row["batch_id"], row["code"], row["dry_weight_g"])
        for row in locked if row["status"] == PalletStatus.AVAILABLE
    ]

    try:
        plan = build_allocation_plan(
            line_rows, available, frozenset(recalled_batches), frozenset(known_batches)
        )
    except (BatchRecalledError, BatchNotFoundError, StockShortError) as error:
        # 整单不扣料：仅落拒绝记录，托盘状态不变。
        connection.execute(requisitions.update().where(
            requisitions.c.id == requisition_id
        ).values(status=RequisitionStatus.REJECTED, allocated_at_ms=None, failure_reason=str(error)))
        record(connection, owner, Action.REQUISITION, requisition_id)
        return _load_result(connection, requisition_id)

    # 整单扣料：写台账并把托盘转为 allocated。
    now = now_ms()
    for pallet_id, (line_id, allocated_g) in plan.assignments.items():
        connection.execute(allocations.insert().values(
            id=new_id(), requisition_id=requisition_id, line_id=line_id,
            pallet_id=pallet_id, allocated_g=allocated_g, created_at_ms=now,
        ))
        updated = connection.execute(pallets.update().where(
            pallets.c.id == pallet_id, pallets.c.status == PalletStatus.AVAILABLE,
        ).values(status=PalletStatus.ALLOCATED)).rowcount
        if updated != 1:  # 并发下被他单抢先，唯一约束也会先一步拦截。
            raise ConcurrencyConflict("托盘已被其他领料单占用")
    record(connection, owner, Action.REQUISITION, requisition_id)
    return _load_result(connection, requisition_id)


def issue_requisition(token: str, note: str | None, lines: list[dict], owner: str) -> dict:
    """提交领料单；配齐才整单扣料，失败整单不扣。带锁冲突重试与幂等返回。"""
    attempt = 0
    while True:
        try:
            with engine.begin() as connection:
                existing = connection.execute(
                    select(requisitions.c.id).where(requisitions.c.client_token == token)
                ).first()
                if existing is not None:
                    # 原单重试：不重复扣料，返回原来的领料结果。
                    return _load_result(connection, existing[0])
                return _issue_once(connection, new_id(), token, note, lines, owner)
        except IntegrityError as error:
            if attempt < _LOCK_RETRIES:
                # 唯一约束冲突（token 或托盘被并发单抢先）；重试后幂等查询返回原单。
                attempt += 1
                time.sleep(0.02 * attempt)
                continue
            raise ConcurrencyConflict("领料单冲突，请用相同 client_token 重试") from error
        except DBAPIError as error:
            sqlstate = getattr(error.orig, "sqlstate", None)
            if sqlstate in _RETRIABLE_SQLSTATE and attempt < _LOCK_RETRIES:
                attempt += 1
                time.sleep(0.02 * attempt)
                continue
            raise ConcurrencyConflict("托盘争用，请稍后用相同 client_token 重试") from error


def recall_batch(batch_id: str, reason: str | None, owner: str) -> dict:
    """质检撤回一批：未扣料托盘转 recalled，已扣料保留来源可追溯。"""
    now = now_ms()
    with engine.begin() as connection:
        rows = [dict(row) for row in connection.execute(
            select(pallets).where(pallets.c.batch_id == batch_id).with_for_update()
        ).mappings()]
        if not rows:
            raise BatchNotFoundError(f"批次 {batch_id} 不存在或没有托盘")
        recalled, kept = [], []
        for row in rows:
            if row["status"] == PalletStatus.AVAILABLE:
                connection.execute(pallets.update().where(pallets.c.id == row["id"]).values(
                    status=PalletStatus.RECALLED, recalled_at_ms=now, recall_reason=reason,
                ))
                recalled.append(row["code"])
            else:
                kept.append({"code": row["code"], "status": row["status"]})
        record(connection, owner, Action.BATCH_RECALL, batch_id)
        return {
            "batch_id": batch_id, "reason": reason,
            "recalled_count": len(recalled), "recalled_codes": recalled,
            "already_allocated": kept, "recalled_at_ms": now,
        }


def get_requisition(requisition_id: str):
    with engine.connect() as connection:
        row = connection.execute(
            select(requisitions.c.id).where(requisitions.c.id == requisition_id)
        ).first()
        return _load_result(connection, row[0]) if row else None


def find_requisition_by_token(token: str):
    with engine.connect() as connection:
        row = connection.execute(
            select(requisitions.c.id).where(requisitions.c.client_token == token)
        ).first()
        return _load_result(connection, row[0]) if row else None


def list_pallets(batch_id: str | None, status: str | None, limit: int, offset: int):
    query = select(pallets)
    if batch_id is not None:
        query = query.where(pallets.c.batch_id == batch_id)
    if status is not None:
        query = query.where(pallets.c.status == status)
    query = query.order_by(
        pallets.c.created_at_ms.desc(), pallets.c.id.desc()
    ).limit(limit).offset(offset)
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


def get_pallet(pallet_id: str):
    """托盘溯源：当前状态 + 若已扣料，给出原领料单与分配重量。"""
    with engine.connect() as connection:
        pallet = connection.execute(
            select(pallets).where(pallets.c.id == pallet_id)
        ).mappings().first()
        if pallet is None:
            return None
        source = connection.execute(
            select(
                allocations.c.requisition_id, allocations.c.allocated_g,
                requisitions.c.client_token, requisitions.c.status.label("requisition_status"),
                requisitions.c.created_at_ms.label("issued_at_ms"),
            ).select_from(
                allocations.join(requisitions, allocations.c.requisition_id == requisitions.c.id)
            ).where(allocations.c.pallet_id == pallet_id)
        ).mappings().first()
        result = dict(pallet)
        result["source"] = dict(source) if source else None
        return result
