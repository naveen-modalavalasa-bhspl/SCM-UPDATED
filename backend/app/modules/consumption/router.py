"""Consumption endpoints. No logic — every route calls the service (rule 2).

`consumption.view` reads, `.create` records, `.reverse` takes an entry back, `.view_all`
widens the list from "my point" to every point. All four are new codes: Admin only until a
job profile ticks them on.
"""
from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.core.pagination import Page, PageParams
from app.modules.consumption import service
from app.modules.consumption.schemas import (
    ConsumptionIn, ConsumptionOut, PointOut, ReverseIn, StockLineOut,
)
from app.platform.rbac import permissions as perms

router = APIRouter(prefix="/api/consumption", tags=["consumption"])


@router.get("/meta")
async def meta(user=Depends(require_permission(perms.CONSUMPTION_VIEW))):
    return service.meta()


@router.get("/my-points", response_model=list[PointOut])
async def my_points(db: AsyncSession = Depends(get_db),
                    user=Depends(require_permission(perms.CONSUMPTION_VIEW))):
    """The points whose shelf this login holds — the only places it can record against."""
    return await service.my_points(db, user)


@router.get("/my-stock", response_model=Page[StockLineOut])
async def my_stock(params: PageParams = Depends(), search: str | None = None,
                   warehouse_id: int | None = None, db: AsyncSession = Depends(get_db),
                   user=Depends(require_permission(perms.CONSUMPTION_CREATE))):
    return await service.my_stock(db, params, user, search=search,
                                  warehouse_id=warehouse_id)


@router.get("", response_model=Page[ConsumptionOut])
async def list_entries(params: PageParams = Depends(), entry_type: str | None = None,
                       status: str | None = None, search: str | None = None,
                       date_from: date | None = None, date_to: date | None = None,
                       warehouse_id: int | None = None, scope: str = "mine",
                       db: AsyncSession = Depends(get_db),
                       user=Depends(require_permission(perms.CONSUMPTION_VIEW))):
    return await service.list_entries(
        db, params, user, entry_type=entry_type, status=status, search=search,
        date_from=date_from, date_to=date_to, warehouse_id=warehouse_id, scope=scope)


@router.post("", response_model=ConsumptionOut, status_code=201)
async def create_entry(body: ConsumptionIn, db: AsyncSession = Depends(get_db),
                       user=Depends(require_permission(perms.CONSUMPTION_CREATE))):
    return await service.create(db, body, user)


@router.get("/{entry_id}", response_model=ConsumptionOut)
async def get_entry(entry_id: int, db: AsyncSession = Depends(get_db),
                    user=Depends(require_permission(perms.CONSUMPTION_VIEW))):
    return await service.get(db, entry_id, user)


@router.post("/{entry_id}/reverse", response_model=ConsumptionOut)
async def reverse_entry(entry_id: int, body: ReverseIn,
                        db: AsyncSession = Depends(get_db),
                        user=Depends(require_permission(perms.CONSUMPTION_REVERSE))):
    return await service.reverse(db, entry_id, body.reason, user)
