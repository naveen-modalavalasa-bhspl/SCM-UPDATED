"""Consumption request and response shapes."""
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.consumption.enums import EntryType, WastageReason
from app.shared.limits import MAX_DOCUMENT_LINES


class ConsumptionLineIn(BaseModel):
    """One line. Names the shelf row it comes off (item + bin + batch + combination), so
    the quantity is drawn from exactly what the user saw in My Stock — no FEFO surprise."""
    item_id: int
    quantity: Decimal = Field(gt=0, max_digits=16, decimal_places=3)
    bin_id: int = 0
    batch_id: int = 0
    brand_id: int = 0
    variant_id: int = 0
    model_id: int = 0


class ConsumptionIn(BaseModel):
    entry_type: EntryType = EntryType.CONSUMPTION
    warehouse_id: int
    consumed_on: date | None = None
    reason: WastageReason | None = None
    remarks: str | None = Field(default=None, max_length=2000)
    items: list[ConsumptionLineIn] = Field(min_length=1, max_length=MAX_DOCUMENT_LINES)


class ReverseIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)


class ConsumptionItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    item_id: int
    item_code: str | None = None
    item_name: str | None = None
    uom_code: str | None = None
    quantity: Decimal
    batch_no: str | None = None
    expiry_date: date | None = None
    brand_id: int = 0
    variant_id: int = 0
    model_id: int = 0


class ConsumptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    consumption_no: str
    entry_type: str
    status: str
    warehouse_id: int
    warehouse_name: str | None = None
    consumed_on: date
    reason: str | None = None
    remarks: str | None = None
    total_qty: Decimal
    line_count: int = 0
    created_by_id: int | None = None
    created_by_name: str | None = None
    created_at: datetime | None = None
    reversed_by_name: str | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None
    can_reverse: bool = False
    items: list[ConsumptionItemOut] = []


class StockLineOut(BaseModel):
    """One shelf row the user holds and may take from."""
    item_id: int
    item_code: str | None = None
    item_name: str | None = None
    uom_code: str | None = None
    warehouse_id: int
    warehouse_name: str | None = None
    bin_id: int = 0
    bin_code: str | None = None
    batch_id: int = 0
    batch_no: str | None = None
    expiry_date: date | None = None
    brand_id: int = 0
    variant_id: int = 0
    model_id: int = 0
    brand_name: str | None = None
    variant_name: str | None = None
    model_name: str | None = None
    available_qty: Decimal
    # False for a serial / IMEI tracked item: those are named unit by unit, which an
    # entry by quantity cannot do, so the screen shows them but does not let them be picked.
    recordable: bool = True
    blocked_reason: str | None = None


class PointOut(BaseModel):
    id: int
    name: str | None = None
