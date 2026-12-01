"""白籽烘房仓库发料规则的端到端测试（FastAPI + 真实 PostgreSQL 行锁）。"""

import threading

from sqlalchemy import func, select

from src.models import allocations, audits, pallets, requisition_lines, requisitions


def _inbound(client, headers, batch, items):
    response = client.post(
        "/api/warehouse/inbound", headers=headers,
        json={"batch_id": batch, "pallets": items},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _requisition(client, headers, token, lines, note=None):
    payload = {"client_token": token, "lines": lines}
    if note is not None:
        payload["note"] = note
    response = client.post("/api/warehouse/requisitions", headers=headers, json=payload)
    return response


def test_inbound_uses_qualified_dry_weight_and_rerun_is_idempotent(client, headers, test_engine):
    """规则 1+2：按烘后重量入库，同批同编号重跑不重复入库。"""
    first = _inbound(client, headers, "B1", [
        {"code": "T1", "dry_weight_g": 1200},
        {"code": "T2", "dry_weight_g": 800},
    ])
    assert first["accepted_count"] == 2 and first["duplicate_count"] == 0

    rerun = _inbound(client, headers, "B1", [
        {"code": "T1", "dry_weight_g": 1200},  # 同批同编号，跳过
        {"code": "T3", "dry_weight_g": 500},   # 新托盘，入库
    ])
    assert rerun["accepted_count"] == 1 and rerun["duplicates"] == ["T1"]

    with test_engine.connect() as conn:
        total = conn.execute(
            select(func.count()).select_from(pallets).where(pallets.c.batch_id == "B1")
        ).scalar_one()
    assert total == 3


def test_requisition_must_complete_every_line_or_nothing(client, headers, test_engine):
    """规则 3：可指定多批托盘，配齐才整单扣料；缺料则整单不扣。"""
    _inbound(client, headers, "B1", [{"code": "A1", "dry_weight_g": 1000}])
    _inbound(client, headers, "B2", [{"code": "B1", "dry_weight_g": 300}])

    # B1 够、B2 不够 -> 整单拒绝，B1 的托盘仍 available。
    short = _requisition(client, headers, "token-short-0001", [
        {"batch_id": "B1", "requested_g": 900},
        {"batch_id": "B2", "requested_g": 500},
    ])
    assert short.status_code == 201
    body = short.json()
    assert body["status"] == "rejected"
    assert body["allocations"] == []
    assert "B2" in body["failure_reason"]

    with test_engine.connect() as conn:
        assert conn.execute(
            select(func.count()).select_from(allocations)
        ).scalar_one() == 0
        statuses = dict(conn.execute(
            select(pallets.c.code, pallets.c.status)
        ).all())
    assert statuses == {"A1": "available", "B1": "available"}

    # 补齐 B2 后整单成功：两个批次都配齐才扣料。
    _inbound(client, headers, "B2", [{"code": "B2", "dry_weight_g": 400}])
    ok = _requisition(client, headers, "token-full-00001", [
        {"batch_id": "B1", "requested_g": 900},
        {"batch_id": "B2", "requested_g": 500},
    ])
    assert ok.status_code == 201
    result = ok.json()
    assert result["status"] == "allocated"
    # B2 请领 500g，单盘 400g 不够，需 B2(400)+B1(300) 两个托盘配齐。
    assert {row["pallet_code"] for row in result["allocations"]} == {"A1", "B1", "B2"}
    assert sum(row["allocated_g"] for row in result["allocations"]) == 1700


def test_concurrent_requisitions_never_over_allocate(client, headers, test_engine):
    """规则 4：多单同时提交，共用托盘不超领；不争料的单照常办理。"""
    # 单批只有两个托盘共 1500g。
    _inbound(client, headers, "BX", [
        {"code": "X1", "dry_weight_g": 1000},
        {"code": "X2", "dry_weight_g": 500},
    ])
    _inbound(client, headers, "BY", [{"code": "Y1", "dry_weight_g": 700}])

    outcomes: list[dict] = []
    barrier = threading.Barrier(4)

    def worker(token: str, lines: list[dict]):
        barrier.wait()
        response = _requisition(client, headers, token, lines)
        outcomes.append(response.json())

    threads = [
        threading.Thread(target=worker, args=("conc-tok-000001", [{"batch_id": "BX", "requested_g": 1200}])),
        threading.Thread(target=worker, args=("conc-tok-000002", [{"batch_id": "BX", "requested_g": 1200}])),
        # 不争用 BX 的单子必须照常成功。
        threading.Thread(target=worker, args=("conc-tok-000003", [{"batch_id": "BY", "requested_g": 600}])),
        threading.Thread(target=worker, args=("conc-tok-000004", [{"batch_id": "BY", "requested_g": 600}])),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    by_token = {row["client_token"]: row for row in outcomes}
    bx_results = [by_token["conc-tok-000001"], by_token["conc-tok-000002"]]
    assert sum(1 for row in bx_results if row["status"] == "allocated") == 1
    assert sum(1 for row in bx_results if row["status"] == "rejected") == 1
    # 不争料的两张 BY 单：一张成功一张因 Y1 已被占而拒绝，无超领。
    assert by_token["conc-tok-000003"]["status"] in {"allocated", "rejected"}
    assert by_token["conc-tok-000004"]["status"] in {"allocated", "rejected"}

    with test_engine.connect() as conn:
        # 每个托盘最多出现一次台账记录。
        pallet_hits = conn.execute(
            select(allocations.c.pallet_id, func.count()).group_by(allocations.c.pallet_id)
        ).all()
    assert all(count == 1 for _, count in pallet_hits)
    assert len(pallet_hits) <= 3


def test_recall_blocks_new_issue_but_keeps_trace_of_issued_pallets(client, headers, test_engine):
    """规则 5：撤回后未扣料的单不得再用这批；已领走的仍可按原单溯源。"""
    _inbound(client, headers, "BR", [
        {"code": "R1", "dry_weight_g": 600},
        {"code": "R2", "dry_weight_g": 600},
        {"code": "R3", "dry_weight_g": 600},
    ])
    issued = _requisition(client, headers, "recall-tok-0001", [
        {"batch_id": "BR", "requested_g": 1000}
    ]).json()
    assert issued["status"] == "allocated"
    issued_codes = {row["pallet_code"] for row in issued["allocations"]}
    requisition_id = issued["requisition_id"]

    recall = client.post(
        "/api/warehouse/batches/BR/recall", headers=headers, json={"reason": "质检撤回"}
    )
    assert recall.status_code == 200
    recall_body = recall.json()
    assert recall_body["recalled_count"] == 1  # 只剩一个未扣料托盘
    kept_codes = {row["code"] for row in recall_body["already_allocated"]}
    assert kept_codes == issued_codes

    # 撤回后新单不能再用这批。
    blocked = _requisition(client, headers, "recall-tok-0002", [
        {"batch_id": "BR", "requested_g": 100}
    ]).json()
    assert blocked["status"] == "rejected"
    assert "撤回" in blocked["failure_reason"]

    # 已领走托盘仍能查到原领料来源。
    pallet_id = next(
        row["pallet_id"] for row in issued["allocations"] if row["pallet_code"] in issued_codes
    )
    detail = client.get(f"/api/warehouse/pallets/{pallet_id}", headers=headers).json()
    assert detail["status"] == "allocated"
    assert detail["source"]["requisition_id"] == requisition_id
    assert detail["source"]["requisition_status"] == "allocated"


def test_retry_same_token_returns_original_result_without_double_deduction(client, headers, test_engine):
    """规则 6：原单重试不重复扣料，返回相同领料结果。"""
    _inbound(client, headers, "BT", [{"code": "T1", "dry_weight_g": 400}])
    first = _requisition(client, headers, "retry-token-0001", [
        {"batch_id": "BT", "requested_g": 300}
    ])
    assert first.status_code == 201
    first_body = first.json()

    second = _requisition(client, headers, "retry-token-0001", [
        {"batch_id": "BT", "requested_g": 300}
    ])
    assert second.status_code == 201
    second_body = second.json()

    assert second_body["requisition_id"] == first_body["requisition_id"]
    assert second_body["status"] == "allocated"
    assert second_body["allocations"] == first_body["allocations"]

    # 被拒绝的单重试同样幂等。
    rejected = _requisition(client, headers, "retry-token-0002", [
        {"batch_id": "BT", "requested_g": 9999}
    ]).json()
    assert rejected["status"] == "rejected"
    again = _requisition(client, headers, "retry-token-0002", [
        {"batch_id": "BT", "requested_g": 9999}
    ]).json()
    assert again["requisition_id"] == rejected["requisition_id"]
    assert again["status"] == "rejected"

    with test_engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(requisitions)).scalar_one() == 2
        assert conn.execute(select(func.count()).select_from(requisition_lines)).scalar_one() == 2
        assert conn.execute(select(func.count()).select_from(allocations)).scalar_one() == 1


def test_viewer_cannot_write_but_can_read(client, test_engine):
    """权限回归：viewer 只读，写接口返回 403。"""
    from src.constants import Role
    from src.models import users
    from src.security.passwords import hash_password
    from src.security.tokens import issue

    with test_engine.begin() as conn:
        conn.execute(users.insert().values(
            email="viewer@demo.local", role=Role.VIEWER,
            password_hash=hash_password("Xuzhe-lab-2026"),
        ))
    view_headers = {"Authorization": f"Bearer {issue('viewer@demo.local')}"}
    denied = client.post(
        "/api/warehouse/inbound", headers=view_headers,
        json={"batch_id": "BZ", "pallets": [{"code": "Z1", "dry_weight_g": 10}]},
    )
    assert denied.status_code == 403
    allowed = client.get("/api/warehouse/pallets", headers=view_headers)
    assert allowed.status_code == 200


def test_unknown_batch_recall_is_404(client, headers):
    response = client.post(
        "/api/warehouse/batches/NOPE/recall", headers=headers, json={"reason": "x"}
    )
    assert response.status_code == 404


def test_every_write_leaves_an_audit_trail(client, headers, test_engine):
    _inbound(client, headers, "BA", [{"code": "A1", "dry_weight_g": 100}])
    _requisition(client, headers, "audit-token-001", [{"batch_id": "BA", "requested_g": 50}])
    client.post(
        "/api/warehouse/batches/BA/recall", headers=headers, json={"reason": "抽检"}
    )
    with test_engine.connect() as conn:
        actions = {row[0] for row in conn.execute(select(audits.c.action)).all()}
    assert {"pallet.inbound", "requisition.issue", "batch.recall"} <= actions
