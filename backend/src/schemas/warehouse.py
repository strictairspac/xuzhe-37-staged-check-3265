from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

BatchRef = Annotated[str, Field(min_length=1, max_length=36)]
PalletCode = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")]
ClientToken = Annotated[str, Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9._-]{8,64}$")]
WeightG = Annotated[int, Field(ge=1, le=10_000_000_000)]


class PalletInboundItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: PalletCode
    dry_weight_g: WeightG


class PalletInbound(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    batch_id: BatchRef
    pallets: list[PalletInboundItem] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def unique_codes(self):
        codes = [item.code for item in self.pallets]
        if len(set(codes)) != len(codes):
            raise ValueError("同一入库批次内托盘编号必须唯一")
        return self


class RequisitionLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_id: BatchRef
    requested_g: WeightG


class RequisitionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    client_token: ClientToken
    note: str | None = Field(default=None, max_length=200)
    lines: list[RequisitionLine] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_batches(self):
        batches = [line.batch_id for line in self.lines]
        if len(set(batches)) != len(batches):
            raise ValueError("同一领料单内每个批次只能出现一行")
        return self


class BatchRecall(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str | None = Field(default=None, max_length=200)


class AllocationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pallet_id: UUID
    pallet_code: str
    batch_id: str
    allocated_g: int


class RequisitionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requisition_id: UUID
    client_token: str
    status: str
    note: str | None
    failure_reason: str | None
    created_at_ms: int
    allocated_at_ms: int | None
    allocations: list[AllocationOut]
