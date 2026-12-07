"""Consumption — an end user records what they used, or wasted, from the stock they hold.

The flow (decided 2026-12-07):

  open My Stock (the shelves of the points this login HOLDS)  ->  pick rows and quantities
  ->  save  ->  the quantity comes off the shelf at once, through `move_stock_out`
  ->  a wrong entry is REVERSED (stock goes back where it came from), never edited.

**Whose stock.** The shelf rule of `inventory.locations.held_location_ids`, per post and
never the reportees': at an LIP or an MDP only the post in the stocking section holds the
shelf, at a main warehouse every linked post does. Somebody who can see a point does not
thereby hold its stock, so seeing is `consumption.view_all`, not a wider "mine".

**Posting.** Every deduction goes through `inventory.service.move_stock_out` (rule 7);
nothing here assigns to `stk_balance`. The ledger head is `RefType.CONSUMPTION` or
`RefType.WASTAGE` — the same two the clinic feed posts under, so reports that read the
ledger need no change, and the two are never one row carrying both numbers.

**What a line names.** The exact shelf row (item + bin + batch + brand/variant/model),
because My Stock showed that row and its free quantity; the save draws from that row only
and refuses what it does not hold. Project-held stock is not offered: `move_stock_out`
draws the no-project pool, and a list that offered more would promise what the save then
refuses.

**Serial and IMEI items are refused.** They are named one unit at a time, and an entry by
quantity would leave the unit rows saying "in stock" for goods that are gone. Other items
are recorded by quantity, exactly as the clinic feed does.

**Reversal** puts back each slice the line drew, at the rate it left at, and says so in the
ledger. It does not re-check anything about the point: the goods came from there.

Chain position: last, beside accounts. It imports inventory (the base) and nothing imports
it.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import NotFoundError, PermissionError_, ValidationError
from app.core.pagination import PageParams
from app.modules.consumption.enums import (
    ENTRY_TYPE_META, NUMBER_SERIES, WASTAGE_REASON_META, ConsumptionStatus, EntryType,
    WastageReason,
)
from app.modules.consumption.models import Consumption, ConsumptionItem
from app.modules.consumption.schemas import ConsumptionIn
from app.modules.inventory import locations
from app.modules.inventory import service as inventory
from app.modules.inventory.models import NO_PROJECT, Stock
from app.platform.rbac import permissions as perms
from app.platform.rbac.service import get_user_permissions
from app.platform.settings.service import write_audit
from app.shared.enums import AuditAction, RefType, StockDirection
from app.shared.masters import combinations
from app.shared.models.master import Item
from app.shared.models.warehouse import Warehouse
from app.shared.numbering import next_number
from app.shared.time import now as ist_now
from app.shared.time import today as ist_today

ZERO = Decimal("0")


def _d(value) -> Decimal:
    return Decimal(str(value if value is not None else 0))


# ---------------------------------------------------------------------------
# Pure rules — no database, tested on their own
# ---------------------------------------------------------------------------

def ref_type_for(entry_type: str) -> str:
    """The stock-ledger head an entry posts under."""
    return (RefType.WASTAGE.value if entry_type == EntryType.WASTAGE.value
            else RefType.CONSUMPTION.value)


def check_entry(entry_type: EntryType | str, reason: WastageReason | str | None,
                consumed_on: date | None, today: date) -> tuple[str | None, date]:
    """The reason and date an entry will carry, or the sentence saying why not.

    A wastage entry says why, because "why was it thrown away" is the only question anyone
    asks of one. A consumption entry carries no reason — one sent anyway is dropped rather
    than stored, so the two kinds read the same wherever they are listed. A date in the
    future is refused: the goods have not been used yet.
    """
    kind = entry_type.value if isinstance(entry_type, EntryType) else str(entry_type)
    why = reason.value if isinstance(reason, WastageReason) else (reason or None)
    if kind == EntryType.WASTAGE.value and not why:
        raise ValidationError("Say why it was wasted — damaged, expired, spoiled, lost or "
                              "other.", field="reason")
    if kind != EntryType.WASTAGE.value:
        why = None
    when = consumed_on or today
    if when > today:
        raise ValidationError("The date of use cannot be in the future.",
                              field="consumed_on")
    return why, when


def untrackable(item) -> str | None:
    """Why an item cannot be recorded by quantity, or None when it can."""
    if bool(getattr(item, "is_serial_tracked", False)):
        return ("This item is tracked by serial number, so it has to be named unit by "
                "unit — an entry by quantity would leave those units showing as in stock.")
    if bool(getattr(item, "is_imei_tracked", False)):
        return ("This item is tracked by IMEI, so it has to be named unit by unit — an "
                "entry by quantity would leave those units showing as in stock.")
    return None


def slices_to_json(slices: list[dict]) -> list[dict]:
    """A drawn slice as JSON: Decimals become strings so a reversal gets back the exact
    number, not a float's neighbour."""
    return [{
        "bin_id": int(s["bin_id"] or 0), "batch_id": int(s["batch_id"] or 0),
        "project_id": int(s["project_id"] or 0),
        "brand_id": int(s.get("brand_id") or 0), "variant_id": int(s.get("variant_id") or 0),
        "model_id": int(s.get("model_id") or 0),
        "qty": str(_d(s["qty"])), "rate": str(_d(s.get("rate"))),
    } for s in slices]


# ---------------------------------------------------------------------------
# Whose stock
# ---------------------------------------------------------------------------

async def held_points(db: AsyncSession, user) -> set[int]:
    """The points whose SHELF this login holds, across every live post — never the
    reportees'. See the module docstring."""
    points: set[int] = set()
    for position_id in await locations.active_positions_of(db, user):
        points |= await locations.held_location_ids(db, position_id, subtree=False)
    return points


async def _can_see_all(db: AsyncSession, user) -> bool:
    return perms.CONSUMPTION_VIEW_ALL in await get_user_permissions(db, user)


async def my_points(db: AsyncSession, user) -> list[dict]:
    points = await held_points(db, user)
    if not points:
        return []
    rows = (await db.execute(
        select(Warehouse.id, Warehouse.name).where(Warehouse.id.in_(points))
        .order_by(Warehouse.name, Warehouse.id))).all()
    return [{"id": r[0], "name": r[1]} for r in rows]


def meta() -> dict:
    return {"entry_types": ENTRY_TYPE_META, "wastage_reasons": WASTAGE_REASON_META}


async def my_stock(db: AsyncSession, params: PageParams, user, *,
                   search: str | None = None, warehouse_id: int | None = None) -> dict:
    """What the user holds and may record against: free stock at their own points.

    Columns are selected one by one, never the whole row: `stk_balance` carries a JSON
    column and a sort over `SELECT *` on it fails at any size ("Out of sort memory", see
    CLAUDE.md).
    """
    empty = {"items": [], "total": 0, "page": params.page, "size": params.size}
    points = await held_points(db, user)
    if warehouse_id is not None:
        points &= {warehouse_id}
    if not points:
        return empty

    cond = [Stock.warehouse_id.in_(points), Stock.project_id == NO_PROJECT,
            Stock.available_qty > 0]
    term = (search or "").strip()
    if term:
        like = f"%{term}%"
        cond.append(or_(Stock.item_name.ilike(like), Stock.item_code.ilike(like),
                        Stock.batch_no.ilike(like)))
    total = await db.scalar(select(func.count()).select_from(Stock).where(*cond)) or 0
    rows = (await db.execute(
        select(Stock.item_id, Stock.item_code, Stock.item_name, Stock.uom_code,
               Stock.warehouse_id, Stock.warehouse_name, Stock.bin_id, Stock.bin_code,
               Stock.batch_id, Stock.batch_no, Stock.expiry_date, Stock.brand_id,
               Stock.variant_id, Stock.model_id, Stock.available_qty)
        .where(*cond)
        .order_by(Stock.item_name, Stock.expiry_date.is_(None), Stock.expiry_date,
                  Stock.id)
        .offset(params.offset).limit(params.size)
    )).all()

    flags = {}
    item_ids = {r.item_id for r in rows}
    if item_ids:
        flags = {i.id: i for i in (await db.execute(
            select(Item.id, Item.is_serial_tracked, Item.is_imei_tracked)
            .where(Item.id.in_(item_ids)))).all()}

    items = []
    for r in rows:
        why = untrackable(flags.get(r.item_id))
        items.append({
            "item_id": r.item_id, "item_code": r.item_code, "item_name": r.item_name,
            "uom_code": r.uom_code, "warehouse_id": r.warehouse_id,
            "warehouse_name": r.warehouse_name, "bin_id": int(r.bin_id or 0),
            "bin_code": r.bin_code, "batch_id": int(r.batch_id or 0),
            "batch_no": r.batch_no, "expiry_date": r.expiry_date,
            "brand_id": int(r.brand_id or 0), "variant_id": int(r.variant_id or 0),
            "model_id": int(r.model_id or 0), "available_qty": _d(r.available_qty),
            "recordable": why is None, "blocked_reason": why,
        })
    await combinations.fill_names(db, items)
    return {"items": items, "total": total, "page": params.page, "size": params.size}


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

async def create(db: AsyncSession, data: ConsumptionIn, user) -> Consumption:
    points = await held_points(db, user)
    if data.warehouse_id not in points:
        raise PermissionError_("You can only record consumption against the stock at the "
                               "point you hold.")
    reason, when = check_entry(data.entry_type, data.reason, data.consumed_on, ist_today())

    warehouse = await db.get(Warehouse, data.warehouse_id)
    if warehouse is None:
        raise NotFoundError("That stocking point no longer exists.")

    item_ids = {line.item_id for line in data.items}
    items = {i.id: i for i in (await db.execute(
        select(Item).where(Item.id.in_(item_ids)))).scalars().all()}
    for line in data.items:
        item = items.get(line.item_id)
        if item is None:
            raise ValidationError("An item on this entry is not in the item master.")
        why = untrackable(item)
        if why:
            raise ValidationError(f"{item.code} — {item.name}: {why}")

    entry_type = data.entry_type.value
    ref_type = ref_type_for(entry_type)
    number = await next_number(db, NUMBER_SERIES)
    doc = Consumption(
        consumption_no=number, entry_type=entry_type,
        status=ConsumptionStatus.POSTED.value,
        warehouse_id=warehouse.id, warehouse_name=warehouse.name,
        consumed_on=when, reason=reason, remarks=(data.remarks or "").strip() or None,
        total_qty=ZERO, created_by_id=getattr(user, "id", None),
        created_by_name=getattr(user, "full_name", None),
        position_id=getattr(user, "active_position_id", None),
    )
    db.add(doc)
    await db.flush()   # the ledger row names the entry, so it needs its id first

    total = ZERO
    for line in data.items:
        item = items[line.item_id]
        qty = _d(line.quantity)
        try:
            slices = await inventory.move_stock_out(
                db, item.id, qty, ref_type=ref_type, ref_id=doc.id, ref_no=number,
                user=user, warehouse_id=warehouse.id, project_id=NO_PROJECT,
                bin_id=line.bin_id, batch_id=line.batch_id,
                brand_id=line.brand_id, variant_id=line.variant_id,
                model_id=line.model_id)
        except ValidationError as exc:
            # The engine says "Insufficient stock for this movement: 4 available, 6
            # required" — true, and useless without the item it is about.
            raise ValidationError(f"{item.code} — {item.name}: {exc.message}") from exc
        # What the draw landed on, for reading the entry later. Batch and expiry come off
        # the shelf row, not the request, so they can never disagree with the stock.
        first = (await db.execute(
            select(Stock.batch_no, Stock.expiry_date).where(
                Stock.item_id == item.id, Stock.warehouse_id == warehouse.id,
                Stock.batch_id == int(line.batch_id or 0)).limit(1))).first()
        db.add(ConsumptionItem(
            consumption_id=doc.id, item_id=item.id, item_code=item.code,
            item_name=item.name, uom_code=getattr(item, "uom_code", None),
            quantity=qty, batch_no=first.batch_no if first else None,
            expiry_date=first.expiry_date if first else None,
            brand_id=int(line.brand_id or 0), variant_id=int(line.variant_id or 0),
            model_id=int(line.model_id or 0), slices=slices_to_json(slices)))
        total += qty
    doc.total_qty = total

    await write_audit(db, entity="consumption", action=AuditAction.CREATE,
                      entity_id=doc.id, entity_no=number, actor=user,
                      after={"entry_type": entry_type, "warehouse": warehouse.name,
                             "lines": len(data.items), "total_qty": str(total)},
                      summary=f"{entry_type.title()} {number} recorded at {warehouse.name}")
    await db.commit()
    return await get(db, doc.id, user)


async def reverse(db: AsyncSession, entry_id: int, reason: str, user) -> Consumption:
    doc = await _load(db, entry_id, lock=True)
    await _assert_visible(db, doc, user)
    if doc.status == ConsumptionStatus.REVERSED.value:
        raise ValidationError("This entry has already been reversed.")

    ref_type = ref_type_for(doc.entry_type)
    for line in doc.items:
        for s in (line.slices or []):
            await inventory.move_stock(
                db, line.item_id, Decimal(s["qty"]), StockDirection.IN.value,
                ref_type, doc.id, f"{doc.consumption_no}/REV", user,
                warehouse_id=doc.warehouse_id, bin_id=int(s["bin_id"]),
                batch_id=int(s["batch_id"]), project_id=int(s["project_id"]),
                rate=Decimal(s["rate"]), brand_id=int(s["brand_id"]),
                variant_id=int(s["variant_id"]), model_id=int(s["model_id"]))

    doc.status = ConsumptionStatus.REVERSED.value
    doc.reversed_by_id = getattr(user, "id", None)
    doc.reversed_by_name = getattr(user, "full_name", None)
    doc.reversed_at = ist_now()
    doc.reversal_reason = reason.strip()
    await write_audit(db, entity="consumption", action=AuditAction.UPDATE,
                      entity_id=doc.id, entity_no=doc.consumption_no, actor=user,
                      before={"status": ConsumptionStatus.POSTED.value},
                      after={"status": ConsumptionStatus.REVERSED.value,
                             "reason": doc.reversal_reason},
                      summary=f"{doc.consumption_no} reversed: {doc.reversal_reason}")
    await db.commit()
    return await get(db, doc.id, user)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

async def _load(db: AsyncSession, entry_id: int, *, lock: bool = False) -> Consumption:
    stmt = (select(Consumption).options(selectinload(Consumption.items))
            .where(Consumption.id == entry_id))
    if lock:
        stmt = stmt.with_for_update()
    doc = (await db.execute(stmt)).scalars().first()
    if doc is None:
        raise NotFoundError("Consumption entry not found.")
    return doc


async def _assert_visible(db: AsyncSession, doc: Consumption, user) -> None:
    if doc.created_by_id is not None and doc.created_by_id == getattr(user, "id", None):
        return
    if doc.warehouse_id in await held_points(db, user):
        return
    if await _can_see_all(db, user):
        return
    raise NotFoundError("Consumption entry not found.")


def _decorate(doc: Consumption, user, holds: set[int], see_all: bool) -> Consumption:
    mine = doc.created_by_id is not None and doc.created_by_id == getattr(user, "id", None)
    doc.line_count = len(doc.items or [])
    doc.can_reverse = (doc.status == ConsumptionStatus.POSTED.value
                       and (mine or doc.warehouse_id in holds or see_all))
    return doc


async def get(db: AsyncSession, entry_id: int, user) -> Consumption:
    doc = await _load(db, entry_id)
    await _assert_visible(db, doc, user)
    await combinations.fill_names(db, list(doc.items or []))
    return _decorate(doc, user, await held_points(db, user), await _can_see_all(db, user))


async def list_entries(db: AsyncSession, params: PageParams, user, *,
                       entry_type: str | None = None, status: str | None = None,
                       search: str | None = None, date_from: date | None = None,
                       date_to: date | None = None, warehouse_id: int | None = None,
                       scope: str = "mine") -> dict:
    """`scope=mine` is the entries this login raised or whose point it holds; `all`
    needs `consumption.view_all`. Ordered by id, never by a date: the id is the insert
    order and unique, so a page boundary cannot repeat or drop a row that shares a date."""
    holds = await held_points(db, user)
    see_all = await _can_see_all(db, user)
    stmt = select(Consumption)
    if scope == "all":
        if not see_all:
            raise PermissionError_("Seeing every entry needs the View all consumption "
                                   "permission.")
    else:
        mine = [Consumption.created_by_id == getattr(user, "id", None)]
        if holds:
            mine.append(Consumption.warehouse_id.in_(holds))
        stmt = stmt.where(or_(*mine))
    if entry_type:
        stmt = stmt.where(Consumption.entry_type == entry_type)
    if status:
        stmt = stmt.where(Consumption.status == status)
    if warehouse_id:
        stmt = stmt.where(Consumption.warehouse_id == warehouse_id)
    if date_from:
        stmt = stmt.where(Consumption.consumed_on >= date_from)
    if date_to:
        stmt = stmt.where(Consumption.consumed_on <= date_to)
    term = (search or "").strip()
    if term:
        like = f"%{term}%"
        stmt = stmt.where(or_(
            Consumption.consumption_no.ilike(like), Consumption.warehouse_name.ilike(like),
            Consumption.id.in_(select(ConsumptionItem.consumption_id).where(or_(
                ConsumptionItem.item_name.ilike(like),
                ConsumptionItem.item_code.ilike(like))))))

    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = list((await db.execute(
        stmt.options(selectinload(Consumption.items))
        .order_by(Consumption.id.desc()).offset(params.offset).limit(params.size)
    )).scalars().all())
    items = [_decorate(d, user, holds, see_all) for d in rows]
    return {"items": items, "total": total, "page": params.page, "size": params.size}
