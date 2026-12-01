from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, Column, ForeignKey, Index, Integer, MetaData, String,
    Table, Text, UniqueConstraint,
)


metadata = MetaData()
users = Table(
    "users", metadata,
    Column("email", String(160), primary_key=True),
    Column("role", String(16), nullable=False),
    Column("password_hash", String(256), nullable=False),
)
inputs = Table(
    "input_batches", metadata,
    Column("id", String(36), primary_key=True),
    Column("label", String(100), nullable=False),
    Column("owner", String(160), ForeignKey("users.email"), nullable=False),
    Column("checksum", String(64), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("is_demo", Boolean, nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
)
runs = Table(
    "runs", metadata,
    Column("id", String(36), primary_key=True),
    Column("input_id", String(36), ForeignKey("input_batches.id"), nullable=False),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Column("finished_at_ms", BigInteger),
    Column("attempts", Integer, nullable=False),
    Column("claim", String(36)),
    Column("lease_at_ms", BigInteger),
    Column("error", Text),
    Index("runs_claim_order", "status", "created_at_ms"),
)
results = Table(
    "run_evidence", metadata,
    Column("run_id", String(36), ForeignKey("runs.id"), primary_key=True),
    Column("checksum", String(64), nullable=False),
    Column("evidence", JSON, nullable=False),
)
audits = Table(
    "audit_events", metadata,
    Column("id", String(36), primary_key=True),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("action", String(32), nullable=False),
    Column("subject", String(36), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Index("audit_created", "created_at_ms"),
)
# ---- 白籽烘房仓库：托盘库存、领料单与扣料台账 ----
pallets = Table(
    "wh_pallets", metadata,
    Column("id", String(36), primary_key=True),
    Column("batch_id", String(36), nullable=False),
    Column("code", String(40), nullable=False),
    Column("dry_weight_g", BigInteger, nullable=False),
    Column("status", String(16), nullable=False),
    Column("owner", String(160), ForeignKey("users.email"), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Column("recalled_at_ms", BigInteger),
    Column("recall_reason", String(200)),
    UniqueConstraint("batch_id", "code", name="uq_wh_pallet_batch_code"),
    CheckConstraint("dry_weight_g > 0", name="ck_wh_pallet_weight_positive"),
    CheckConstraint(
        "status IN ('available','allocated','recalled')", name="ck_wh_pallet_status",
    ),
    Index("ix_wh_pallet_batch", "batch_id"),
    Index("ix_wh_pallet_status", "status"),
)
requisitions = Table(
    "wh_requisitions", metadata,
    Column("id", String(36), primary_key=True),
    Column("client_token", String(64), nullable=False),
    Column("owner", String(160), ForeignKey("users.email"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("note", String(200)),
    Column("created_at_ms", BigInteger, nullable=False),
    Column("allocated_at_ms", BigInteger),
    Column("failure_reason", String(200)),
    UniqueConstraint("client_token", name="uq_wh_requisition_token"),
    CheckConstraint("status IN ('allocated','rejected')", name="ck_wh_requisition_status"),
    Index("ix_wh_requisition_owner", "owner"),
)
requisition_lines = Table(
    "wh_requisition_lines", metadata,
    Column("id", String(36), primary_key=True),
    Column("requisition_id", String(36), ForeignKey("wh_requisitions.id"), nullable=False),
    Column("batch_id", String(36), nullable=False),
    Column("requested_g", BigInteger, nullable=False),
    CheckConstraint("requested_g > 0", name="ck_wh_line_weight_positive"),
    Index("ix_wh_line_requisition", "requisition_id"),
    Index("ix_wh_line_batch", "batch_id"),
)
allocations = Table(
    "wh_allocations", metadata,
    Column("id", String(36), primary_key=True),
    Column("requisition_id", String(36), ForeignKey("wh_requisitions.id"), nullable=False),
    Column("line_id", String(36), ForeignKey("wh_requisition_lines.id"), nullable=False),
    Column("pallet_id", String(36), ForeignKey("wh_pallets.id"), nullable=False),
    Column("allocated_g", BigInteger, nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    UniqueConstraint("pallet_id", name="uq_wh_allocation_pallet"),
    CheckConstraint("allocated_g > 0", name="ck_wh_allocation_positive"),
    Index("ix_wh_allocation_requisition", "requisition_id"),
    Index("ix_wh_allocation_line", "line_id"),
)
