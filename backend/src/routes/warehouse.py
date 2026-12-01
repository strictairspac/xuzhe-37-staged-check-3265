from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from src.constants import PalletStatus
from src.domain.warehouse import BatchNotFoundError
from src.repositories.warehouse import (
    ConcurrencyConflict,
    find_requisition_by_token,
    get_pallet,
    get_requisition,
    inbound_pallets,
    issue_requisition,
    list_pallets,
    recall_batch,
)
from src.schemas.warehouse import (
    BatchRecall,
    PalletInbound,
    RequisitionCreate,
)
from src.security.access import Actor, actor, can_write

router = APIRouter(prefix="/api/warehouse", tags=["warehouse"])


@router.post("/inbound", status_code=201)
def inbound(body: PalletInbound, current: Actor = Depends(can_write)):
    try:
        return inbound_pallets(
            body.batch_id, [item.model_dump() for item in body.pallets], current.email
        )
    except ConcurrencyConflict as error:
        raise HTTPException(409, str(error)) from error


@router.get("/pallets", dependencies=[Depends(actor)])
def pallets(
    batch_id: str | None = Query(default=None, min_length=1, max_length=36),
    status: PalletStatus | None = Query(default=None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return {
        "items": list_pallets(batch_id, None if status is None else str(status), limit, offset),
        "limit": limit, "offset": offset,
    }


@router.get("/pallets/{pallet_id}", dependencies=[Depends(actor)])
def pallet_detail(pallet_id: UUID):
    row = get_pallet(str(pallet_id))
    if row is None:
        raise HTTPException(404, "Pallet not found")
    return row


@router.post("/requisitions", status_code=201)
def submit_requisition(body: RequisitionCreate, current: Actor = Depends(can_write)):
    try:
        return issue_requisition(
            body.client_token, body.note,
            [line.model_dump() for line in body.lines], current.email,
        )
    except ConcurrencyConflict as error:
        raise HTTPException(409, str(error)) from error


@router.get("/requisitions/by-token/{client_token}", dependencies=[Depends(actor)])
def requisition_by_token(client_token: str):
    if len(client_token) > 64:
        raise HTTPException(404, "Requisition not found")
    row = find_requisition_by_token(client_token)
    if row is None:
        raise HTTPException(404, "Requisition not found")
    return row


@router.get("/requisitions/{requisition_id}", dependencies=[Depends(actor)])
def requisition_detail(requisition_id: UUID):
    row = get_requisition(str(requisition_id))
    if row is None:
        raise HTTPException(404, "Requisition not found")
    return row


@router.post("/batches/{batch_id}/recall")
def recall(batch_id: str, body: BatchRecall, current: Actor = Depends(can_write)):
    if len(batch_id) > 36:
        raise HTTPException(404, "Batch not found")
    try:
        return recall_batch(batch_id, body.reason, current.email)
    except BatchNotFoundError as error:
        raise HTTPException(404, str(error)) from error
