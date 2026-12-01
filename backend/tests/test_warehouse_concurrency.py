"""并发压力：多线程同时争抢同一批托盘，验证不超领、不出现脏写/死锁。"""

import threading

from sqlalchemy import func, select

from src.models import allocations, pallets
from src.repositories.warehouse import inbound_pallets, issue_requisition


def test_concurrent_identical_inbound_never_duplicates(client, headers, test_engine):
    """同一批同一编号被两个线程同时入库：最终只有一行，重跑识别为重复。"""
    barrier = threading.Barrier(2)
    replies: list[dict] = []
    errors: list[Exception] = []

    def worker():
        barrier.wait()
        try:
            replies.append(inbound_pallets(
                "BI", [{"code": "I1", "dry_weight_g": 250}], "operator@demo.local"
            ))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    accepted = sum(reply["accepted_count"] for reply in replies)
    duplicates = sum(reply["duplicate_count"] for reply in replies)
    assert accepted == 1 and duplicates == 1
    with test_engine.connect() as conn:
        count = conn.execute(
            select(func.count()).select_from(pallets).where(
                pallets.c.batch_id == "BI", pallets.c.code == "I1"
            )
        ).scalar_one()
    assert count == 1


def test_many_threads_compete_without_over_allocation(client, headers, test_engine):
    # 4 个托盘共 2400g，8 张单各请领 1000g，最多只能成功 2 张。
    inbound_pallets("BC", [
        {"code": f"C{i}", "dry_weight_g": 600} for i in range(1, 5)
    ], "operator@demo.local")

    results: list[dict] = []
    errors: list[Exception] = []
    barrier = threading.Barrier(8)

    def worker(index: int):
        barrier.wait()
        try:
            results.append(issue_requisition(
                f"stress-token-{index:04d}", None,
                [{"batch_id": "BC", "requested_g": 1000}],
                "operator@demo.local",
            ))
        except Exception as error:  # 允许 409 冲突，但不允许数据错乱
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    assert len(results) == 8
    allocated = [row for row in results if row["status"] == "allocated"]
    rejected = [row for row in results if row["status"] == "rejected"]
    assert len(allocated) == 2
    assert len(rejected) == 6

    with test_engine.connect() as conn:
        rows = conn.execute(
            select(allocations.c.pallet_id, func.count())
            .group_by(allocations.c.pallet_id)
        ).all()
        # 每个托盘台账恰好一条，无超领。
        assert all(count == 1 for _, count in rows)
        assert len(rows) == 4
        statuses = dict(conn.execute(
            select(pallets.c.code, pallets.c.status)
        ).all())
    assert set(statuses.values()) == {"allocated"}


def test_disjoint_batches_never_block_each_other(client, headers, test_engine):
    inbound_pallets("D1", [{"code": "D1A", "dry_weight_g": 500}], "operator@demo.local")
    inbound_pallets("D2", [{"code": "D2A", "dry_weight_g": 500}], "operator@demo.local")

    results: list[dict] = []
    barrier = threading.Barrier(2)

    def worker(token: str, batch: str):
        barrier.wait()
        results.append(issue_requisition(
            token, None, [{"batch_id": batch, "requested_g": 400}],
            "operator@demo.local",
        ))

    threads = [
        threading.Thread(target=worker, args=("disjoint-0001", "D1")),
        threading.Thread(target=worker, args=("disjoint-0002", "D2")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert all(row["status"] == "allocated" for row in results)
    assert len({row["requisition_id"] for row in results}) == 2
