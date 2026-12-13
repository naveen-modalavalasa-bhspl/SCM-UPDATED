"""Inventory business logic. The base module — imports nothing from app.modules.

Physical stock changes go ONLY through move_stock(); reservation columns go ONLY
through allocation.py. Nothing else assigns to stk_balance.
"""
import json
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import String, bindparam, case, cast, func, select, or_, and_, text, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import NotFoundError, PermissionError_, ValidationError
from app.core.pagination import PageParams, paginate
from app.modules.inventory import allocation, availability, hooks, locations
from app.modules.inventory.enums import AdjustmentStatus, CycleCountStatus, STOStatus
from app.modules.inventory.models import (
    NO_BATCH, NO_BIN, NO_PROJECT, Allocation, AllocationItem, MaterialRequest,
    MaterialRequestItem, MRQtyChange, Reservation, Stock,
    StockMovement, StockAdjustment, StockAdjustmentItem, StockTransferOrder,
    StockTransferOrderItem, CycleCount, CycleCountItem, Reservation, STO_KIND_TRANSFER,
)
from app.platform.hcm.models import HcmEmployee, HcmFacility, HcmOffice, HcmPosition
from app.shared import ceiling
from app.platform.rbac import permissions as perms
from app.platform.rbac.models import Role, UserRole
from app.platform.rbac.service import get_user_permissions
from app.platform.admin.notifications import recipients_for
from app.platform.notifications import service as notifications
from app.platform.rules import evaluator as rules
from app.platform.settings.service import get_setting, set_setting, write_audit
from app.platform.workflow import engine
from app.shared.scope import rung_for, scope_condition
from app.shared.enums import (
    AdjustmentReason, ApprovalAction, AuditAction, DocType, IndentStatus,
    InstanceStatus, MRStatus,
    Priority, RequisitionStatus, RefType, ReservationStatus, ScopeRung, StockDirection, UserRole as RoleCode,
)
from app.shared.models.base import utcnow
from app.shared.models.master import Item, Project, Uom
from app.shared.models.warehouse import Warehouse, WarehouseLocation
from app.shared.numbering import next_number
from app.shared.time import now as ist_now, today as ist_today
from app.shared.time import to_ist
from app.shared.masters import combinations


logger = logging.getLogger(__name__)


def _d(value) -> Decimal:
    return Decimal(str(value))


def _aware(value: datetime | None) -> datetime | None:
    """Force a datetime read back from MySQL into UTC-aware.

    `stk_balance.last_movement_at` is a plain DateTime, so aiomysql hands it back
    naive while `utcnow()` is tz-aware — subtracting the two raised
    "can't subtract offset-naive and offset-aware datetimes" on every
    GET /api/stock/ageing. Normalising on read is the fix that needs no migration.
    """
    if value is None:
        return None
    return to_ist(value)


def _as_date(value) -> date | None:
    """`expiry_date` is a DATE, but batch snapshots have landed as datetimes;
    subtracting one from `date.today()` is the same TypeError one line down."""
    if value is None:
        return None
    return value.date() if isinstance(value, datetime) else value


async def _batch_snapshot(db: AsyncSession, batch_id: int) -> tuple[str | None, date | None]:
    """Resolve batch values for the stock balance snapshot columns."""
    if not batch_id:
        return None, None
    row = (await db.execute(
        text("SELECT batch_no, expiry_date FROM stk_batches WHERE id = :batch_id"),
        {"batch_id": batch_id},
    )).mappings().one_or_none()
    return (row["batch_no"], row["expiry_date"]) if row else (None, None)


async def _warehouse_ids_for_user(db: AsyncSession, user) -> set[int] | None:
    """Warehouses visible to this login; None means the admin/global scope."""
    if user is None:
        return None
    is_admin = (await db.execute(
        select(Role.id)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(
            UserRole.employee_id == user.id,
            Role.code == RoleCode.ADMIN.value,
            Role.is_active.is_(True),
        )
        .limit(1)
    )).scalar_one_or_none()
    if is_admin is not None:
        return None
    user_permissions = await get_user_permissions(
        db, user, getattr(user, "active_position_id", None),
    )
    if perms.ADMIN_SETTINGS_MANAGE in user_permissions:
        return None
    # Inventory decides which warehouse fills an indent, so it needs the whole
    # network, not the one office the login sits in.
    if perms.STOCK_VIEW_ALL in user_permissions:
        return None

    # The job profile's data scope decides how far down the chain this login sees.
    # It is the SAME dropdown that governs indents and warehouse documents, so moving
    # a DM from "own documents" to "reporting line" widens his stock view too, and
    # taking him off an approval ladder does not narrow it — the ladder says who signs,
    # the rung says who may look.
    rung = await rung_for(db, user)
    if rung is ScopeRung.ALL:
        return None

    office_id = getattr(user, "office_id", None)
    project_id = getattr(user, "project_id", None)

    # BUG_SCM_012 — scoped to the post being worked as, not the person. One human
    # holding a Store Keeper and a DEO post in the same office read the LIP's stock
    # from both, because this floor matched the EMPLOYEE's office. With a post in hand,
    # the floor is the shelves that post holds (`locations.held_location_ids`), and
    # the subtree rungs descend from that post alone.
    active_position = getattr(user, "active_position_id", None)
    if active_position is not None:
        own = await locations.held_location_ids(db, active_position, subtree=False)
        if rung is ScopeRung.PROJECT and project_id is not None:
            return own | await _project_warehouse_ids(db, project_id)
        if rung in (ScopeRung.SUBTREE, ScopeRung.OFFICE):
            return own | await locations.held_location_ids(
                db, active_position, subtree=True)
        return own

    # Points this person holds directly: they are its incharge, or it hangs off their
    # own office. This is the SELF floor — no rung is ever narrower than "mine".
    own_conditions = [Warehouse.incharge_id == user.id]
    if office_id is not None:
        own_conditions.extend((
            Warehouse.office_id == office_id,
            HcmFacility.office_id == office_id,
        ))
    own = set((await db.execute(
        select(Warehouse.id)
        .outerjoin(HcmFacility, HcmFacility.id == Warehouse.facility_id)
        .where(Warehouse.is_active.is_(True), or_(*own_conditions))
    )).scalars().all())

    if rung is ScopeRung.PROJECT and project_id is not None:
        # Everything in the project, however it is tagged.
        return own | await _project_warehouse_ids(db, project_id)

    if rung in (ScopeRung.SUBTREE, ScopeRung.OFFICE):
        # The REPORTING TREE, walked through hcm_positions.parent_position_id — every
        # point tagged to a position under this one, so a DM finds the OE and the LIPs
        # below him. OFFICE gets it too: an office head who cannot see the points
        # inside his own office is not scoped, he is blindfolded.
        subtree = await locations.warehouses_visible_to(db, user)
        return own | subtree if subtree else own

    # SELF, or a rung whose data is missing: only what this login holds itself.
    return own


async def _project_warehouse_ids(db: AsyncSession, project_id: int) -> set[int]:
    """Every active point in the project, however it is tagged."""
    return set((await db.execute(
        select(Warehouse.id)
        .outerjoin(HcmFacility, HcmFacility.id == Warehouse.facility_id)
        .outerjoin(HcmOffice, HcmOffice.id == func.coalesce(
            Warehouse.office_id, HcmFacility.office_id))
        .join(HcmEmployee, HcmEmployee.office_id == HcmOffice.id)
        .where(Warehouse.is_active.is_(True),
               HcmEmployee.project_id == project_id)
    )).scalars().all())


async def warehouse_ids_for_user(db: AsyncSession, user) -> set[int] | None:
    """Public alias — later modules (warehouse, procurement) scope their documents
    to the same warehouse set the inventory screens use, so the two can never
    disagree about which docks a login can see. None means unrestricted."""
    return await _warehouse_ids_for_user(db, user)


async def drawable_warehouse_ids(db: AsyncSession, user) -> set[int] | None:
    """Points this login may DRAW FROM when it decides an allocation. None = every one.

    The UNION of the two rules that were being applied separately, and disagreeing:
    the stocking points tagged to this person's own posts and their reportees'
    (`locations.location_ids_for_user`), plus whatever their job profile's data scope
    opens up (`warehouse_ids_for_user` — admin, `stock.view_all`, and the ALL /
    PROJECT / OFFICE rungs).

    The allocation screen read the tagging alone, so a login granted "All projects"
    in Settings > Job Profiles was still shown `available 0` for stock sitting outside
    their own reporting tree, and the whole line fell through to procurement. Union,
    never intersection: widening a profile must not be able to take away a point
    somebody can reach today, and a narrow rung must not take away their own shelf.

    Visibility only. Who may SIGN is untouched — `create_allocation_for_indent` still
    classifies OWN_STOCK_ALLOCATION vs ALLOCATION off the reporting subtree alone, so
    drawing from a point outside your own tree still goes up the inventory ladder
    rather than approving itself.
    """
    if user is None:
        return None
    allowed = await warehouse_ids_for_user(db, user)
    if allowed is None:
        return None
    return allowed | await locations.location_ids_for_user(db, user)


async def _scoped_warehouse_ids(
    db: AsyncSession, user, warehouse_id: int | None = None,
) -> set[int] | None:
    allowed = await _warehouse_ids_for_user(db, user)
    if allowed is not None and warehouse_id is not None and warehouse_id not in allowed:
        raise PermissionError_("Warehouse is outside your assigned office")
    if warehouse_id is not None:
        return {warehouse_id}
    return allowed


async def _can_view_valuation(db: AsyncSession, user) -> bool:
    if user is None:
        return True
    user_permissions = await get_user_permissions(
        db, user, getattr(user, "active_position_id", None),
    )
    return perms.STOCK_VALUATION_VIEW in user_permissions


def _apply_warehouse_scope(stmt, column, warehouse_ids: set[int] | None):
    return stmt if warehouse_ids is None else stmt.where(column.in_(warehouse_ids))


def costed_value_sum(qty_col, rate_col, price_col):
    """The one expression for what stock on hand is worth.

    A balance row that was never costed carries `valuation_rate` 0 — a GRN raised
    against an indent has no price to quote. Zero is not "worthless", it is "not
    known here", so the item's last costed price stands in. That is what
    get_stock_valuation() has always done in Python; the two SQL callers summed
    `total_qty * valuation_rate` with no fallback and so reported a SMALLER number
    than Inventory > Overview for the very same stock. One expression, three
    screens, so they cannot drift apart again.

    Takes columns rather than a model so it works over a subquery as well as over
    Stock itself. `price_col` must be reached by an OUTER join — an inner join here
    would silently drop balance rows whose item is missing and change the count.
    """
    return func.coalesce(func.sum(qty_col * case(
        (or_(rate_col.is_(None), rate_col == 0), func.coalesce(price_col, 0)),
        else_=rate_col,
    )), 0)


# ---------------- stock: the single mutation point ----------------

async def default_warehouse_for_facility(db: AsyncSession, facility_id: int) -> Warehouse:
    """The whs_warehouses row that stocks an HCM facility.

    Callers that only know a facility land here. One is created on first use if the
    facility has no warehouse yet, so a receipt is never blocked by missing master data.
    """
    warehouse = (await db.execute(
        select(Warehouse).where(Warehouse.facility_id == facility_id,
                                Warehouse.is_active.is_(True))
        .order_by(Warehouse.id).limit(1)
    )).scalar_one_or_none()
    if warehouse is not None:
        return warehouse

    facility = await db.get(HcmFacility, facility_id)
    warehouse = Warehouse(
        code=f"FAC-{facility_id}",
        name=facility.name if facility else f"Facility {facility_id}",
        facility_id=facility_id,
        facility_name=facility.name if facility else None,
    )
    db.add(warehouse)
    await db.flush()
    return warehouse


async def move_stock(db: AsyncSession, item_id: int, qty, direction: str,
                     ref_type: str, ref_id: int, ref_no: str, user,
                     warehouse_id: int | None = None, facility_id: int | None = None,
                     bin_id: int = NO_BIN, batch_id: int = NO_BATCH,
                     project_id: int = NO_PROJECT, rate=None,
                     serial_numbers: list[str] | None = None,
                     pack_text: str | None = None,
                     brand_id: int = 0, variant_id: int = 0,
                     model_id: int = 0) -> Stock:
    """The ONLY function that changes stock. Always writes a stk_ledger row.

    `brand_id` / `variant_id` / `model_id` name the item's COMBINATION (2026-10-23)
    and are part of the stock row's key, like the batch: 0 is "none named".

    Either warehouse_id or facility_id must be given; a facility resolves to its
    default warehouse, so callers that only know a facility keep working.

    `rate` is the unit cost the goods arrived at, and only means anything on an
    inward move. It belongs here rather than in the GRN because valuation lives on
    `stk_balance`, and rule 7 says nothing but this function assigns to that table.
    Without it every balance row kept `valuation_rate = 0` and the warehouse read
    "Stock value on hand ₹ 0" no matter how much had been received.

    `serial_numbers` names the UNITS this movement carried — the codes the warehouse
    module claimed off `whs_serial_numbers` for this leg. Passed in rather than read
    here because inventory is the base module and may not touch a `whs_` table
    (rule 5). Omitted (None) it falls back to the lot's own `stk_balance.serial_number`,
    which is what every caller did before and is still right for a move that names no
    units of its own. Without it the ledger's `serial_numbers` column was NULL on
    every row ever written, because that fallback column is NULL on every balance row.
    """
    qty = _d(qty)
    if qty <= 0:
        raise ValidationError("Stock movement quantity must be positive")

    if warehouse_id is None:
        if facility_id is None:
            raise ValidationError("move_stock needs a warehouse_id or a facility_id")
        warehouse_id = (await default_warehouse_for_facility(db, facility_id)).id

    bin_id, batch_id, project_id = bin_id or NO_BIN, batch_id or NO_BATCH, \
        project_id or NO_PROJECT
    brand_id, variant_id, model_id = int(brand_id or 0), int(variant_id or 0), int(model_id or 0)
    batch_no, expiry_date = await _batch_snapshot(db, batch_id)

    # stk_balance.item_id is a hard FK to mst_items. Inserting a row for an item that
    # is not there raised a bare IntegrityError from deep inside the flush — the
    # putaway-confirm 500. Check first so the caller is told which item is missing
    # instead of being handed a driver error, and so nothing half-posts.
    item = await db.get(Item, item_id)
    if item is None:
        raise ValidationError(
            f"Item {item_id} does not exist in the item master, so no stock movement "
            f"can be recorded against it. Fix the document's item before retrying."
        )
    warehouse = await db.get(Warehouse, warehouse_id)
    if warehouse is None:
        raise ValidationError(f"Warehouse {warehouse_id} does not exist")

    # The bin's code, for the same reason the warehouse's and the item's names are
    # read here: every name on a stock row and on a ledger row is a SNAPSHOT, so the
    # row still reads correctly after somebody renames the thing. `bin_code` was the
    # one nobody filled — balance rows got theirs later from the warehouse module and
    # ledger rows never got one at all, which is why the Bin column on the ledger
    # screen was empty on every row ever written.
    #
    # Raw SQL, not the model: `whs_warehouse_locations` belongs to the warehouse
    # module, and inventory is the base module that imports no module (rule 5). The
    # same dodge `rbac/service.py` uses to read `inv_position_locations`.
    bin_code = None
    if bin_id and bin_id != NO_BIN:
        bin_code = await db.scalar(
            text("SELECT code FROM whs_warehouse_locations WHERE id = :bin_id"),
            {"bin_id": bin_id},
        )

    stock = (await db.execute(
        select(Stock).where(Stock.item_id == item_id,
                            Stock.warehouse_id == warehouse_id,
                            Stock.bin_id == bin_id,
                            Stock.batch_id == batch_id,
                            Stock.project_id == project_id,
                            Stock.brand_id == brand_id,
                            Stock.variant_id == variant_id,
                            Stock.model_id == model_id)
        .with_for_update()
    )).scalar_one_or_none()

    if stock is None:
        stock = Stock(warehouse_id=warehouse_id,
                      warehouse_name=warehouse.name,
                      item_id=item_id,
                      item_code=item.code,
                      item_name=item.name,
                      uom_code=item.uom_code,
                      bin_id=bin_id, bin_code=bin_code,
                      batch_id=batch_id, batch_no=batch_no,
                      expiry_date=expiry_date, project_id=project_id,
                      brand_id=brand_id, variant_id=variant_id, model_id=model_id,
                      available_qty=Decimal("0"), total_qty=Decimal("0"))
        try:
            # Nested so a lost race rolls back only this INSERT. Two putaways into the
            # same item/warehouse/bin/batch/project both see no row, both insert, and
            # the second hits uq_stk_balance_item_wh_bin_batch_proj. The row the winner
            # created is the one we wanted, so re-read it and carry on. The add() has to
            # happen inside the savepoint, or the rollback leaves it pending and the
            # next flush retries the same failing INSERT.
            async with db.begin_nested():
                db.add(stock)
                await db.flush()
        except IntegrityError:
            stock = (await db.execute(
                select(Stock).where(Stock.item_id == item_id,
                                    Stock.warehouse_id == warehouse_id,
                                    Stock.bin_id == bin_id,
                                    Stock.batch_id == batch_id,
                                    Stock.project_id == project_id,
                                    Stock.brand_id == brand_id,
                                    Stock.variant_id == variant_id,
                                    Stock.model_id == model_id)
                .with_for_update()
            )).scalar_one_or_none()
            if stock is None:
                raise
    elif batch_id != NO_BATCH and batch_no is not None:
        # Repair older snapshot rows when their next real stock movement touches them.
        stock.batch_no = batch_no
        stock.expiry_date = expiry_date

    delta = qty if direction == StockDirection.IN.value else -qty
    new_balance = (stock.available_qty or Decimal("0")) + delta
    if new_balance < 0:
        raise ValidationError("Insufficient stock for this movement")
    stock.available_qty = new_balance
    # total = what is on hand: free, spoken for but not yet issued, and in flight.
    # `transit_qty` was left out of this sum, so anything that ever set it would have
    # watched the quantity vanish from `total_qty` on the very next movement — while
    # `get_item_availability` went on reporting it. Nothing writes transit today, so
    # this is the latent case being closed, not a live correction.
    stock.total_qty = (new_balance
                       + (stock.reserved_qty or Decimal("0"))
                       + (stock.transit_qty or Decimal("0")))
    stock.last_movement_at = utcnow()

    unit_cost = _d(rate) if rate is not None else Decimal("0")
    if direction == StockDirection.IN.value and unit_cost <= 0:
        # No rate on the document. A GRN raised against an indent rather than a PO has
        # no price to quote, and leaving the cost at zero is not "unknown", it is a
        # claim that the goods are worthless — which is what put ₹0 against real stock
        # and made the value tile meaningless. Fall back to the last known cost for
        # the item (`mst_items.purchase_price`, written here on every priced inward),
        # so the valuation is the best figure the system actually holds.
        unit_cost = _d(getattr(item, "purchase_price", None) or 0)
    if direction == StockDirection.IN.value and unit_cost > 0:
        # Weighted average, not "latest wins": a hundred units bought at 10 and ten
        # at 100 are worth 1,910, and overwriting the rate would call them 11,000.
        held = stock.total_qty - qty
        previous = _d(stock.valuation_rate)
        stock.valuation_rate = (
            ((held * previous) + (qty * unit_cost)) / stock.total_qty
            if stock.total_qty > 0 and held > 0 and previous > 0
            else unit_cost
        )
        # The item-level fallback the masters overhaul kept for exactly this: a
        # cost for screens that value stock without a balance row to read.
        item.purchase_price = unit_cost

    # stk_balance.stock_value was never written — only the rate was — so the column
    # stayed 0 on every row and the Value column read "Not costed" against stock that
    # had a perfectly good rate beside it. Value is rate * what is on hand, restated
    # on every move so the two can never disagree.
    posted_rate = _d(stock.valuation_rate) or _d(getattr(item, "purchase_price", None) or 0)
    stock.stock_value = (stock.total_qty * posted_rate).quantize(Decimal("0.01"))

    movement = StockMovement(
        warehouse_id=warehouse_id,
        warehouse_name=stock.warehouse_name,
        item_id=item_id, item_code=stock.item_code, item_name=stock.item_name,
        uom_code=stock.uom_code,
        # bin_code as well as bin_id: every other name on this row is snapshotted
        # (warehouse, item, batch) because a ledger row has to still read correctly
        # after the thing it names is renamed. The bin was the one that was not, so
        # the Bin column on the ledger screen was blank on every row ever written.
        # `or stock.bin_code`: a balance row that predates this carries the code the
        # warehouse module stamped on it later, and that is still the right name.
        bin_id=bin_id, bin_code=bin_code or stock.bin_code,
        batch_id=batch_id, batch_no=batch_no, project_id=project_id,
        brand_id=brand_id, variant_id=variant_id, model_id=model_id,
        direction=direction, quantity=qty, balance_after=new_balance,
        rate=posted_rate,
        value=(qty * posted_rate).quantize(Decimal("0.01")),
        # The units this leg carried, when the caller knows them. `is not None` and
        # not `or`: an empty list is a caller saying "this move named no units", and
        # must not silently fall back to the lot's.
        serial_numbers=(serial_numbers if serial_numbers is not None
                        else stock.serial_number),
        ref_type=ref_type, ref_id=ref_id, ref_no=ref_no,
        # The packs this movement was, when the caller knows them (inventory is the
        # base module and may not read a pack itself — rule 5).
        pack_text=(pack_text or None) and pack_text[:300],
        created_by_id=user.id, created_by_name=user.full_name,
    )
    db.add(movement)
    await db.flush()

    # Goods arrived: tell whoever registered (the AIMS outbox). Each hook runs in its
    # own savepoint and can never fail this movement — see `hooks.fire_stock_in`.
    if (direction == StockDirection.IN.value and hooks.ON_STOCK_IN
            and ref_type in hooks.STOCK_IN_REF_TYPES):
        await hooks.fire_stock_in(db, movement, user)

    # Warehouse-wide availability after this move, and what it was a moment ago.
    if direction == StockDirection.OUT.value:
        after = await _available_at(db, item_id, warehouse_id)
        await notify_if_below_minimum(db, item_id, warehouse_id,
                                      after + float(qty), after)

    # NOTE 2026-08-21 — a stock increase used to have to WAKE any allocation parked on
    # AWAITING_PROCUREMENT, and getting that wiring right at every doorway (putaway,
    # GRN, transfer in, return to stock, adjustment) was a recurring source of live
    # defects. Nothing to wake any more: a signed allocation is terminal, and what an
    # indent is still owed is recomputed on read from the shelf and the open material
    # requests. Arriving stock changes that answer by existing.
    return stock


def take_units(codes: list[str] | None, count) -> list[str] | None:
    """Pop the first `count` unit codes off `codes`, mutating it.

    One document line can be satisfied from several balance rows, and each of those
    slices writes its OWN ledger row. Handing every slice the line's whole code list
    would report the same unit as having moved three times, so the list is consumed
    front-to-back and each slice keeps only its share. `None` in, `None` out: a caller
    that names no units still gets the old fallback behaviour.
    """
    if codes is None:
        return None
    wanted = int(_d(count))
    taken = codes[:wanted]
    del codes[:wanted]
    return taken


async def move_stock_out(
    db: AsyncSession,
    item_id: int,
    qty,
    *,
    ref_type: str,
    ref_id: int,
    ref_no: str,
    user,
    warehouse_id: int,
    project_id: int = NO_PROJECT,
    bin_id: int | None = None,
    batch_id: int | None = None,
    serial_numbers: list[str] | None = None,
    pack_text: str | None = None,
    brand_id: int | None = None,
    variant_id: int | None = None,
    model_id: int | None = None,
) -> list[dict]:
    """Issue stock across matching balance rows using move_stock() for every slice.

    The combination (2026-10-23) narrows like the batch: None draws from any, a
    number from that combination only. Returns the slices drawn — bin, batch,
    project, brand / variant / model, quantity and the units — so a caller moving the
    goods somewhere else can put each slice down as exactly what it was.

    A document that does not specify a bin means "pick from available stock", not
    "bulk bin 0". This matters after put-away, when valid stock no longer sits in the
    bulk balance.

    `serial_numbers` is the units the caller claimed for this whole quantity; it is
    split across the slices in order. The list is COPIED before it is consumed, so a
    caller can pass the same line's list twice without it emptying underneath them.
    """
    wanted = _d(qty)
    if wanted <= 0:
        raise ValidationError("Stock movement quantity must be positive")

    stmt = select(Stock).where(
        Stock.item_id == item_id,
        Stock.warehouse_id == warehouse_id,
        Stock.project_id == (project_id or NO_PROJECT),
        Stock.available_qty > 0,
    )
    if bin_id is not None:
        stmt = stmt.where(Stock.bin_id == (bin_id or NO_BIN))
    if batch_id is not None:
        stmt = stmt.where(Stock.batch_id == (batch_id or NO_BATCH))
    if brand_id is not None:
        stmt = stmt.where(Stock.brand_id == int(brand_id or 0),
                          Stock.variant_id == int(variant_id or 0),
                          Stock.model_id == int(model_id or 0))
    rows = list((await db.execute(
        stmt.order_by(
            Stock.expiry_date.is_(None),
            Stock.expiry_date.asc(),
            Stock.bin_id,
            Stock.id,
        ).with_for_update()
    )).scalars().all())

    available = sum((row.available_qty or Decimal("0") for row in rows), Decimal("0"))
    if available < wanted:
        raise ValidationError(
            f"Insufficient stock for this movement: {available} available, {wanted} required"
        )

    remaining = wanted
    pool = list(serial_numbers) if serial_numbers is not None else None
    slices: list[dict] = []
    for row in rows:
        if remaining <= 0:
            break
        take = min(remaining, row.available_qty or Decimal("0"))
        units = take_units(pool, take)
        slices.append({"bin_id": row.bin_id, "batch_id": row.batch_id,
                       "project_id": row.project_id, "brand_id": row.brand_id or 0,
                       "variant_id": row.variant_id or 0, "model_id": row.model_id or 0,
                       "qty": take, "serial_numbers": units,
                       "rate": row.valuation_rate})
        await move_stock(
            db,
            item_id=item_id,
            qty=take,
            direction=StockDirection.OUT.value,
            ref_type=ref_type,
            ref_id=ref_id,
            ref_no=ref_no,
            user=user,
            warehouse_id=warehouse_id,
            bin_id=row.bin_id,
            batch_id=row.batch_id,
            project_id=row.project_id,
            serial_numbers=units,
            pack_text=pack_text,
            brand_id=row.brand_id, variant_id=row.variant_id, model_id=row.model_id,
        )
        remaining -= take
    return slices


def slice_combination(slice_: dict) -> dict:
    """A drawn slice's brand / variant / model, as `move_stock` takes it."""
    return {"brand_id": slice_["brand_id"], "variant_id": slice_["variant_id"],
            "model_id": slice_["model_id"]}


def single_combination(slices: list[dict]) -> dict | None:
    """The one combination a draw came out of, or None when it was mixed / none."""
    combos = {(s["brand_id"], s["variant_id"], s["model_id"]) for s in slices}
    if len(combos) != 1:
        return None
    b, v, m = combos.pop()
    return {"brand_id": b, "variant_id": v, "model_id": m} if b else None


async def rehome_balance(db: AsyncSession, stock: Stock, *, to_bin_id: int,
                         ref_type: str, ref_id: int, ref_no: str, user,
                         serial_numbers: list[str] | None = None) -> Decimal:
    """Move a WHOLE balance row to another location in the same warehouse.

    Free and reserved alike, with its valuation and its holds, and nothing else about
    it changing — item, batch and project are the same; only the address moves. Used to
    give stock that was banked with no location (bin 0) a location once its warehouse
    starts keeping them (`warehouse/unlocated.py`).

    Rule 7, in both halves: the goods move OUT and IN through `move_stock`, which
    writes the two ledger rows that make the move traceable, and the reservation
    columns move only through `allocation` — lifted before, set down after, inside this
    transaction so the stock is never briefly free to another document.

    Carried at the row's OWN rate, and the item's last purchase price is left as it
    was: `move_stock` treats a priced inward as the newest cost of the item, and a
    re-address is not a purchase. Returns the quantity moved (free + reserved);
    `transit_qty` is not moved (nothing writes it) and is left where it is.
    """
    stock = await db.get(Stock, stock.id, with_for_update=True)
    to_bin_id = int(to_bin_id or NO_BIN)
    if stock is None or int(stock.bin_id or NO_BIN) == to_bin_id:
        return Decimal("0")
    lifted = await allocation.lift_for_rehome(db, stock)
    qty = _d(stock.available_qty or 0)
    if qty <= 0:
        return Decimal("0")

    item = await db.get(Item, stock.item_id)
    purchase_price = getattr(item, "purchase_price", None)
    rate = _d(stock.valuation_rate) if _d(stock.valuation_rate) > 0 else None
    common = dict(ref_type=ref_type, ref_id=ref_id, ref_no=ref_no, user=user,
                  warehouse_id=stock.warehouse_id, batch_id=stock.batch_id,
                  project_id=stock.project_id, serial_numbers=serial_numbers,
                  brand_id=stock.brand_id or 0, variant_id=stock.variant_id or 0,
                  model_id=stock.model_id or 0)
    # IN before OUT: the warehouse's total never dips by the quantity in between, so
    # the move cannot set off a "below minimum" alert for stock that never left.
    landed = await move_stock(db, item_id=stock.item_id, qty=qty,
                              direction=StockDirection.IN.value, bin_id=to_bin_id,
                              rate=rate, **common)
    await move_stock(db, item_id=stock.item_id, qty=qty,
                     direction=StockDirection.OUT.value, bin_id=stock.bin_id, **common)
    if item is not None:
        item.purchase_price = purchase_price
    await allocation.set_down_after_rehome(db, lifted, landed)
    return qty


async def transfer_stock(db: AsyncSession, item_id: int, qty, user,
                         from_warehouse_id: int, to_warehouse_id: int,
                         from_project_id: int = NO_PROJECT,
                         to_project_id: int = NO_PROJECT,
                         ref_no: str | None = None) -> None:
    """Move quantity between warehouses or projects as two balanced ledger rows.

    This is how stock changes project: two rows, and mst_items is never touched.
    """
    if (from_warehouse_id, from_project_id) == (to_warehouse_id, to_project_id):
        raise ValidationError("Transfer source and destination are the same")
    if await db.get(Warehouse, from_warehouse_id) is None \
            or await db.get(Warehouse, to_warehouse_id) is None:
        raise NotFoundError("Transfer warehouse not found")

    # OUT first: if the source is short, it raises before anything is credited. Each
    # slice lands under the brand / variant / model it left as (2026-10-23).
    for slice_ in await move_stock_out(
            db, item_id=item_id, qty=qty, ref_type=RefType.TRANSFER.value,
            ref_id=to_warehouse_id, ref_no=ref_no, user=user,
            warehouse_id=from_warehouse_id, project_id=from_project_id):
        await move_stock(db, item_id=item_id, qty=slice_["qty"],
                         direction=StockDirection.IN.value, ref_type=RefType.TRANSFER.value,
                         ref_id=from_warehouse_id, ref_no=ref_no, user=user,
                         warehouse_id=to_warehouse_id, project_id=to_project_id,
                         **slice_combination(slice_))


#: What the stock grid is being asked to show. Not a document status — a view mode —
#: so it lives with the query it drives rather than in shared/enums.
#:   available — drawable now: something on hand AND something unreserved
#:   all       — every row, however empty or spoken for
#:   zero      — nothing on hand at all
#:   reserved  — stock on hand, all of it committed to an allocation
STOCK_VIEWS = ("available", "all", "zero", "reserved")


async def _zero_stock_items_query(
    db: AsyncSession, *, item_id: int | None = None, warehouse_id: int | None = None,
    project_id: int | None = None, search: str | None = None,
    category_id: int | None = None, below_reorder: bool = False, user=None,
):
    """Active catalogue items whose total stock in the visible scope is zero.

    `stk_balance` only exists after a movement, so filtering that table can never
    show an item that has never been received. This master-driven query is the zero
    view's deliberate exception to the normal balance-row grid.
    """
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    stock_conditions = [Stock.item_id == Item.id]
    if warehouse_ids is not None:
        stock_conditions.append(Stock.warehouse_id.in_(warehouse_ids))
    if project_id is not None:
        stock_conditions.append(Stock.project_id == project_id)
    floor_locations = await locations.floor_location_ids_for_user(db, user)
    if floor_locations is not None:
        stock_conditions.append(Stock.bin_id.in_(floor_locations))
    total_in_scope = select(func.coalesce(func.sum(Stock.total_qty), 0)).where(
        *stock_conditions).scalar_subquery()

    stmt = select(Item).where(Item.is_active.is_(True), total_in_scope <= 0)
    if item_id is not None:
        stmt = stmt.where(Item.id == item_id)
    if category_id is not None:
        stmt = stmt.where(Item.category_id == category_id)
    if search:
        like = f"%{search}%"
        stmt = stmt.where(or_(Item.code.like(like), Item.name.like(like),
                              Item.barcode_value.like(like)))
    if below_reorder:
        stmt = stmt.where(Item.reorder_level > 0)
    return stmt, warehouse_ids


async def _zero_stock_rows(db: AsyncSession, params: PageParams, *, item_id=None,
                           warehouse_id=None, project_id=None, search=None,
                           category_id=None, below_reorder=False, user=None) -> dict:
    stmt, _ = await _zero_stock_items_query(
        db, item_id=item_id, warehouse_id=warehouse_id, project_id=project_id,
        search=search, category_id=category_id, below_reorder=below_reorder, user=user)
    total = int(await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = (await db.execute(stmt.order_by(Item.name).offset(params.offset).limit(params.size))).scalars().all()
    warehouse_name = "All accessible warehouses"
    if warehouse_id is not None:
        warehouse_name = (await db.scalar(select(Warehouse.name).where(Warehouse.id == warehouse_id))
                          or f"Warehouse {warehouse_id}")
    rows = [SimpleNamespace(
        # Negative IDs identify a catalogue-only row: it has no stock lot to open.
        id=-item.id, item_id=item.id, item_code=item.code, item_name=item.name,
        category_name=item.category_name, warehouse_id=warehouse_id or 0,
        warehouse_name=warehouse_name, uom_code=item.uom_code, bin_id=NO_BIN,
        bin_code=None, batch_id=NO_BATCH, batch_no=None, expiry_date=None,
        project_id=project_id or NO_PROJECT, project_name=None, serial_number=None,
        asset_code=None, consumable_code=None, available_qty=0, reserved_qty=0,
        transit_qty=0, total_qty=0, valuation_rate=0, stock_value=0,
        last_movement_at=None, updated_at=None, reorder_level=float(item.reorder_level or 0),
        barcode_value=item.barcode_value, uom_name=None,
    ) for item in items]
    return {"items": rows, "total": total, "page": params.page, "size": params.size}


def brand_filter(raw: str | None) -> list[int] | None:
    """`?brand_ids=9,0` — the brands a stock screen is narrowed to (2026-12-13).

    Several may be picked; `0` is stock booked in before brands were recorded ("No
    brand"), which is its own row everywhere and must be pickable like any brand. Blank
    or unparseable parts are dropped, so a stray comma narrows nothing by accident.
    """
    if not raw:
        return None
    ids = [int(part) for part in str(raw).split(",") if part.strip().isdigit()]
    return ids or None


async def _stock_query(db: AsyncSession, item_id: int | None = None,
                       warehouse_id: int | None = None, project_id: int | None = None,
                       bin_id: int | None = None, search: str | None = None,
                       category_id: int | None = None, batch_no: str | None = None,
                       include_zero: bool = False, expiring_in_days: int | None = None,
                       expiry_status: str | None = None, expiry_from: date | None = None,
                       expiry_to: date | None = None, expired_in_last_days: int | None = None,
                       below_reorder: bool = False, *,
                       stock_view: str | None = None, user=None,
                       brand_ids: list[int] | None = None):
    """Every filter the stock balance screen offers, applied once.

    The list and its KPI tiles have to agree, so they cannot each build their own
    WHERE clause — the tiles used to be summed in the browser over whichever page had
    been fetched, which made every number a function of the page size.
    """
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    stmt = _apply_warehouse_scope(select(Stock), Stock.warehouse_id, warehouse_ids)
    floor_locations = await locations.floor_location_ids_for_user(db, user)
    if floor_locations is not None:
        stmt = stmt.where(Stock.bin_id.in_(floor_locations))
    if item_id is not None:
        stmt = stmt.where(Stock.item_id == item_id)
    if project_id is not None:
        stmt = stmt.where(Stock.project_id == project_id)
    if bin_id is not None:
        stmt = stmt.where(Stock.bin_id == bin_id)
    if batch_no:
        stmt = stmt.where(Stock.batch_no.like(f"%{batch_no}%"))
    if brand_ids:
        # Indexed column on the lot row itself: no join, and every reader of this
        # query — the grid, the grouped view and the tiles — narrows the same way.
        stmt = stmt.where(Stock.brand_id.in_(brand_ids))
    # `include_zero` is the old boolean and still answers for callers that pass it;
    # `stock_view` supersedes it. The boolean could only ever ask one question, and
    # "there is none left" and "there is some but it is all spoken for" are different
    # answers a storekeeper needs to tell apart.
    view = stock_view or ("all" if include_zero else "available")
    if view == "available":
        # Drawable NOW: zero available is nothing anybody can take, whether the lot is
        # empty or its 40 units are all reserved against an allocation. Both tests, or
        # a fully-reserved lot reads as stock on a screen whose only question is what
        # can be given out.
        stmt = stmt.where(Stock.total_qty > 0, Stock.available_qty > 0)
    elif view == "zero":
        stmt = stmt.where(Stock.total_qty <= 0)
    elif view == "reserved":
        stmt = stmt.where(Stock.total_qty > 0, Stock.available_qty <= 0)
    # "all" narrows nothing.
    if expiring_in_days is not None:
        today_date = utcnow().date()
        cutoff = today_date + timedelta(days=expiring_in_days)
        stmt = stmt.where(Stock.expiry_date.isnot(None), Stock.expiry_date >= today_date, Stock.expiry_date <= cutoff)
    if expiry_status == "expired":
        stmt = stmt.where(Stock.expiry_date.isnot(None), Stock.expiry_date < utcnow().date())
    if expiry_from is not None:
        stmt = stmt.where(Stock.expiry_date >= expiry_from)
    if expiry_to is not None:
        stmt = stmt.where(Stock.expiry_date <= expiry_to)
    if expired_in_last_days is not None:
        today_date = utcnow().date()
        start_date = today_date - timedelta(days=expired_in_last_days)
        stmt = stmt.where(Stock.expiry_date.isnot(None), Stock.expiry_date >= start_date, Stock.expiry_date < today_date)
    if search:
        # One box covers what a store user actually types: item code or name, the batch,
        # the bin, a serial off a label, or a scanned item barcode.
        like = f"%{search}%"
        barcoded = select(Item.id).where(
            or_(Item.barcode_value == search, Item.code == search))
        stmt = stmt.where(or_(
            Stock.item_code.like(like), Stock.item_name.like(like),
            Stock.batch_no.like(like), Stock.bin_code.like(like),
            # serial_number is a JSON list of the units in the lot. Cast to text and
            # LIKE it: scanning a label has to find the lot holding that serial, and
            # a JSON column has no LIKE of its own.
            cast(Stock.serial_number, String).like(like),
            Stock.asset_code.like(like), Stock.consumable_code.like(like),
            Stock.item_id.in_(barcoded),
        ))
    if category_id is not None:
        stmt = stmt.where(Stock.item_id.in_(
            select(Item.id).where(Item.category_id == category_id)))
    if below_reorder:
        # The whole comparison in SQL. It used to select only "items that HAVE a
        # reorder level" and then drop the rest out of the page in Python, which
        # rewrote `total` to the size of the page — page 2 of a below-reorder list
        # showed rows page 1 had already shown, and the count was never the count.
        stmt = stmt.where(Stock.item_id.in_(
            select(Item.id).where(Item.reorder_level > 0)
        )).where(Stock.available_qty < (
            select(Item.reorder_level).where(Item.id == Stock.item_id).scalar_subquery()
        ))
    return stmt


async def list_stock(db: AsyncSession, params: PageParams, item_id: int | None = None,
                     warehouse_id: int | None = None, project_id: int | None = None,
                     bin_id: int | None = None, search: str | None = None,
                     category_id: int | None = None, batch_no: str | None = None,
                     include_zero: bool = False, expiring_in_days: int | None = None,
                     expiry_status: str | None = None, expiry_from: date | None = None,
                     expiry_to: date | None = None, expired_in_last_days: int | None = None,
                     below_reorder: bool = False, *,
                     stock_view: str | None = None, user=None,
                     brand_ids: str | None = None) -> dict:
    """The stock balance grid."""
    brands = brand_filter(brand_ids)
    if stock_view == "zero":
        # Master-driven: includes items that have never had a stk_balance row.
        return await _zero_stock_rows(
            db, params, item_id=item_id, warehouse_id=warehouse_id,
            project_id=project_id, search=search, category_id=category_id,
            below_reorder=below_reorder, user=user)
    stmt = await _stock_query(
        db, item_id, warehouse_id, project_id, bin_id, search, category_id, batch_no,
        include_zero, expiring_in_days, expiry_status, expiry_from, expiry_to,
        expired_in_last_days, below_reorder, stock_view=stock_view, user=user,
        brand_ids=brands,
    )

    # One lot is one row per brand (2026-12-13): ordered so a lot's brands sit together
    # — item, point, batch, location, then brand — and with the id last so a page
    # boundary never splits ties differently twice.
    page = await paginate(db, stmt.order_by(
        Stock.item_name, Stock.warehouse_id, Stock.batch_id, Stock.bin_id,
        Stock.brand_id, Stock.id), params)

    # Category and reorder level live on mst_items, not stk_balance. One lookup per
    # page fills the non-financial display fields.
    ids = {row.item_id for row in page["items"]}
    if ids:
        cols = (await db.execute(
            select(Item.id, Item.category_name, Item.reorder_level, Item.barcode_value)
            .where(Item.id.in_(ids))
        )).all()
        by_id = {c.id: c for c in cols}
        for row in page["items"]:
            item = by_id.get(row.item_id)
            row.category_name = item.category_name if item else None
            row.reorder_level = float(item.reorder_level or 0) if item else 0.0
            row.barcode_value = item.barcode_value if item else None
        await _fill_uom_names(db, page["items"])
        pipeline = await stock_pipeline(
            db, warehouse_ids={row.warehouse_id for row in page["items"]}, item_ids=ids)
        for row in page["items"]:
            figures = pipeline.get((row.warehouse_id, row.item_id), {})
            for key in ("issued_pending_qty", "outgoing_qty", "incoming_qty"):
                setattr(row, key, float(figures.get(key, 0)))
        held = await _indent_held_by_stock(db, [row.id for row in page["items"]])
        for row in page["items"]:
            setattr(row, "indent_held_qty", float(held.get(row.id, 0)))
        await fill_combination_names(db, page["items"])
    return page


async def fill_combination_names(db: AsyncSession, rows) -> None:
    """Name each row's brand / variant / model (2026-10-23)."""
    await combinations.fill_names(db, rows)


async def list_stock_grouped(db: AsyncSession, params: PageParams,
                           item_id: int | None = None,
                           warehouse_id: int | None = None,
                           project_id: int | None = None,
                           search: str | None = None,
                           category_id: int | None = None,
                           batch_no: str | None = None,
                           below_reorder: bool = False, *,
                           stock_view: str | None = None, user=None,
                           brand_ids: str | None = None,
                           by_brand: bool = False) -> dict:
    """One row per item per point with the batches tucked inside the card.

    `by_brand` (2026-12-13) is the Brand view: one row per item, point AND brand /
    variant / model — "Mouse · Central WH · Logitech 6", "… · Dell 4" — whose rows add
    up to the item overview's. Without it each row says how many brands it holds
    (`brand_count`), so "2 brands" can be offered without a second request.

    The LOT list is the ledger truth; this is the READING list — "what do we
    have of this item here, how much is set aside, and in which batches". Lots
    that another document has fully reserved still count in the face totals
    (they are stock on the shelf), and the reserved face figure is the sum so a
    reservation moved by `place` can never read as disappeared.
    """
    brands = brand_filter(brand_ids)
    lot = (await _stock_query(
        db, item_id, warehouse_id, project_id, None, search, category_id,
        batch_no, True, None, None, None, None, None, below_reorder,
        stock_view="all", user=user, brand_ids=brands)).subquery()
    combo_cols = ((lot.c.brand_id, lot.c.variant_id, lot.c.model_id) if by_brand else ())
    # Brands held, counted only over lots that still hold something — an emptied lot
    # of a brand is history, not a brand on the shelf.
    brand_count = func.count(func.distinct(case(
        (lot.c.total_qty > 0, func.concat(lot.c.brand_id, "-", lot.c.variant_id, "-",
                                          lot.c.model_id)))))
    groups = (select(lot.c.warehouse_id, lot.c.warehouse_name, lot.c.item_id,
                     lot.c.item_code, lot.c.item_name, lot.c.uom_code,
                     func.sum(lot.c.total_qty).label("total_qty"),
                     func.sum(lot.c.available_qty).label("available_qty"),
                     func.sum(lot.c.reserved_qty).label("reserved_qty"),
                     func.count(lot.c.id).label("lots"),
                     brand_count.label("brand_count"),
                     *combo_cols)
              .group_by(lot.c.warehouse_id, lot.c.warehouse_name, lot.c.item_id,
                        lot.c.item_code, lot.c.item_name, lot.c.uom_code, *combo_cols)
              .order_by(lot.c.item_name, lot.c.warehouse_id, *combo_cols))
    # An item a point no longer holds is not a row of the stock balance — it only
    # appears on the "zero stock" view, which exists to list exactly those.
    if stock_view != "zero":
        groups = groups.having(func.sum(lot.c.total_qty) > 0)
    if stock_view == "available":
        groups = groups.having(func.sum(lot.c.available_qty) > 0)
    elif stock_view == "reserved":
        groups = groups.having(func.sum(lot.c.available_qty) <= 0,
                               func.sum(lot.c.total_qty) > 0)
    elif stock_view == "zero":
        groups = groups.having(func.sum(lot.c.total_qty) <= 0)
    total = int(await db.scalar(
        select(func.count()).select_from(groups.subquery())) or 0)
    page_rows = (await db.execute(
        groups.offset(params.offset).limit(params.size))).all()
    # A row is (point, item) — or (point, item, brand, variant, model) in the Brand view.
    def row_key(r) -> tuple:
        return ((int(r[0]), int(r[2]), int(r[11] or 0), int(r[12] or 0), int(r[13] or 0))
                if by_brand else (int(r[0]), int(r[2])))

    def lot_key(row) -> tuple:
        return ((int(row.warehouse_id), int(row.item_id), int(row.brand_id or 0),
                 int(row.variant_id or 0), int(row.model_id or 0))
                if by_brand else (int(row.warehouse_id), int(row.item_id)))

    keys = [row_key(r) for r in page_rows]
    lots_by_key: dict[tuple[int, int], list] = {k: [] for k in keys}
    held_by_key: dict[tuple[int, int], Decimal] = {k: Decimal("0") for k in keys}
    if keys:
        wh_ids = {k[0] for k in keys}
        item_ids = {k[1] for k in keys}
        lot_stmt = select(Stock).where(Stock.warehouse_id.in_(wh_ids),
                                       Stock.item_id.in_(item_ids))
        if brands:
            lot_stmt = lot_stmt.where(Stock.brand_id.in_(brands))
        lot_rows = (await db.execute(lot_stmt)).scalars().all()
        wanted = set(keys)
        lot_ids: list[int] = []
        for row in lot_rows:
            key = lot_key(row)
            if key in wanted:
                lots_by_key[key].append(row)
                lot_ids.append(int(row.id))
        held = await _indent_held_by_stock(db, lot_ids)
        stock_by_id = {int(r.id): r for rows in lots_by_key.values() for r in rows}
        for stock_id, qty in held.items():
            row = stock_by_id.get(int(stock_id))
            if row is not None:
                key = lot_key(row)
                held_by_key[key] = held_by_key.get(key, Decimal("0")) + qty
    item_ids = {k[1] for k in keys}
    meta: dict = {}
    if item_ids:
        cols = (await db.execute(
            select(Item.id, Item.category_name, Item.reorder_level)
            .where(Item.id.in_(item_ids)))).all()
        meta = {c[0]: c for c in cols}
        await _fill_uom_names_for_groups(db, item_ids)
    items = []
    for page_row in page_rows:
        (wh_id, wh_name, it_id, it_code, it_name, uom, tot, avl, res, lotn,
         brands_held) = page_row[:11]
        key = row_key(page_row)
        batches: dict[int, dict] = {}
        live_lots = 0
        for row in lots_by_key.get(key, []):
            # An emptied lot (issued out, moved to Unlocated) is history, not a batch
            # on the shelf — the card lists only what is actually there.
            if Decimal(str(row.total_qty or 0)) <= 0 and stock_view != "zero":
                continue
            live_lots += 1
            b = batches.setdefault(int(row.batch_id or 0), {
                "batch_id": int(row.batch_id or 0), "batch_no": row.batch_no,
                "expiry_date": row.expiry_date, "total_qty": Decimal("0"),
                "available_qty": Decimal("0"), "reserved_qty": Decimal("0"),
                "bins": set(), "bin_codes": []})
            b["total_qty"] += Decimal(str(row.total_qty or 0))
            b["available_qty"] += Decimal(str(row.available_qty or 0))
            b["reserved_qty"] += Decimal(str(row.reserved_qty or 0))
            if row.bin_id and row.bin_id not in b["bins"]:
                b["bins"].add(int(row.bin_id))
                if row.bin_code and len(b["bin_codes"]) < 5:
                    b["bin_codes"].append(row.bin_code)
        batch_rows = sorted(
            batches.values(),
            key=lambda b: (b["expiry_date"] is None, b["expiry_date"] or date.max,
                           b["batch_id"]))
        m = meta.get(it_id)
        items.append({
            "item_id": it_id, "item_code": it_code, "item_name": it_name,
            "category_name": m[1] if m else None,
            "uom_code": uom, "uom_name": _GROUP_UOM.get(it_id),
            "warehouse_id": int(wh_id), "warehouse_name": wh_name,
            "total_qty": float(tot or 0), "available_qty": float(avl or 0),
            "reserved_qty": float(res or 0),
            "indent_held_qty": float(held_by_key.get(key, Decimal("0"))),
            "lots": live_lots if stock_view != "zero" else int(lotn or 0),
            "brand_count": int(brands_held or 0),
            # The Brand view's own combination; absent on the item overview.
            **({"brand_id": key[2], "variant_id": key[3], "model_id": key[4],
                "no_brand": not key[2]} if by_brand else {}),
            # Reserved is stated ONCE, for the whole item at this point: an indent
            # sets aside a quantity, never a batch — the batch is picked FEFO at issue —
            # so a per-batch reserved figure would only say where the bookkeeping sits.
            "batches": [{
                "batch_id": b["batch_id"], "batch_no": b["batch_no"],
                "expiry_date": b["expiry_date"],
                "total_qty": float(b["total_qty"]),
                "available_qty": float(b["available_qty"]),
                "reserved_qty": 0.0,
                "indent_held_qty": 0.0, "bins": len(b["bins"]),
                "bin_codes": b["bin_codes"]} for b in batch_rows],
        })
    if by_brand:
        await fill_combination_names(db, items)
        for row in items:
            if not row["brand_id"]:
                row["brand_name"] = "No brand"
    return {"items": items, "total": total, "page": params.page, "size": params.size}


_GROUP_UOM: dict[int, str | None] = {}


async def _fill_uom_names_for_groups(db: AsyncSession, item_ids: set[int]) -> None:
    """UOM display names for the grouped cards. Module-level cache per call set."""
    _GROUP_UOM.clear()
    if not item_ids:
        return
    rows = (await db.execute(
        select(Item.id, Item.uom_code, Uom.name).select_from(Item)
        .outerjoin(Uom, Uom.code == Item.uom_code)
        .where(Item.id.in_(item_ids)))).all()
    for item_id, code, name in rows:
        _GROUP_UOM[int(item_id)] = name or code


async def _indent_held_by_stock(db: AsyncSession, stock_ids) -> dict[int, Decimal]:
    """How much of each balance row's `reserved_qty` is an indent's quantity hold.

    An approved allocation sets aside a QUANTITY of the item at the point; the row its
    hold happens to sit on is bookkeeping, re-pointed onto whatever batch the
    storekeeper picks FEFO at issue time. Screens use this to keep that hold off the
    batch and show it against the item instead.
    """
    ids = [i for i in stock_ids if i]
    if not ids:
        return {}
    return {
        stock_id: Decimal(str(qty or 0)) for stock_id, qty in (await db.execute(
            select(Reservation.stock_id, func.sum(Reservation.quantity))
            .where(Reservation.stock_id.in_(ids),
                   Reservation.ref_type == RefType.RESERVATION.value,
                   Reservation.status == ReservationStatus.ACTIVE.value)
            .group_by(Reservation.stock_id)
        )).all()
    }


#: Consignment statuses that mean "on the road": gated out, and not yet signed for or
#: inwarded at the far end. DELIVERED stays in — the carrier says it arrived, the
#: receiving point has not taken it onto a shelf. `out_dispatches.status` values
#: (warehouse's enum; inventory may not import it — rule 5).
_ON_THE_ROAD = ("DISPATCHED", "IN_TRANSIT", "DELIVERED")


async def stock_pipeline(db: AsyncSession, *, warehouse_ids=None, item_ids=None
                         ) -> dict[tuple[int, int], dict[str, Decimal]]:
    """REQ_032: what is between shelves, per (warehouse, item). READ, never stored.

    `stk_balance.transit_qty` was never written by anything, so the grid's "In transit"
    was always 0. Rather than start keeping a second copy of facts the warehouse
    documents already hold — and have to keep it right through every cancel, split,
    partial receipt and forward — the figures are derived from those documents:

      issued_pending  a posted OUT issue still at ISSUED, raised for an indent/STR or
                      an STO: off the shelf, not yet on a consignment that has gone.
      outgoing        consignment lines out of this point, on the road.
      incoming        consignment lines addressed to this point, on the road.

    `warehouse_ids` / `item_ids` of None mean "no narrowing". Three grouped queries,
    whatever the page size.
    """
    from sqlalchemy import column, table

    issues = table("out_issues", column("id"), column("warehouse_id"), column("status"),
                   column("direction"), column("is_stock_posted"), column("indent_id"),
                   column("parent_issue_id"))
    issue_lines = table("out_issue_items", column("issue_id"), column("item_id"),
                        column("issued_qty"), column("indent_item_id"))
    dispatches = table("out_dispatches", column("id"), column("warehouse_id"),
                       column("to_warehouse_id"), column("status"))
    dispatch_lines = table("out_dispatch_items", column("dispatch_id"), column("item_id"),
                           column("quantity"))

    def narrow(stmt, wh_col, item_col):
        if warehouse_ids is not None:
            stmt = stmt.where(wh_col.in_(warehouse_ids or {0}))
        if item_ids is not None:
            stmt = stmt.where(item_col.in_(item_ids or {0}))
        return stmt

    out: dict[tuple[int, int], dict[str, Decimal]] = {}

    def add(rows, key: str) -> None:
        for wh, item, qty in rows:
            if wh is None or item is None:
                continue
            slot = out.setdefault((int(wh), int(item)), {
                "issued_pending_qty": Decimal("0"), "outgoing_qty": Decimal("0"),
                "incoming_qty": Decimal("0")})
            slot[key] += Decimal(str(qty or 0))

    pending = narrow(
        select(issues.c.warehouse_id, issue_lines.c.item_id,
               func.sum(issue_lines.c.issued_qty))
        .select_from(issue_lines.join(issues, issues.c.id == issue_lines.c.issue_id))
        .where(issues.c.status == "ISSUED", issues.c.direction == "OUT",
               issues.c.is_stock_posted.is_(True),
               # Only an issue that is going somewhere: against an indent/STR (header
               # or line — a consolidated issue names its indents per line) or
               # executing an STO. A direct issue to a department is consumed where it
               # stands, never gets a consignment, and would sit here for ever.
               or_(issues.c.indent_id.is_not(None),
                   issue_lines.c.indent_item_id.is_not(None),
                   issues.c.id.in_(select(StockTransferOrder.issue_id)
                                   .where(StockTransferOrder.issue_id.is_not(None))),
                   # ...or a floor piece of a split STO issue.
                   issues.c.parent_issue_id.in_(
                       select(StockTransferOrder.issue_id)
                       .where(StockTransferOrder.issue_id.is_not(None))))),
        issues.c.warehouse_id, issue_lines.c.item_id,
    ).group_by(issues.c.warehouse_id, issue_lines.c.item_id)
    add((await db.execute(pending)).all(), "issued_pending_qty")

    road = dispatch_lines.join(dispatches, dispatches.c.id == dispatch_lines.c.dispatch_id)
    for wh_col, key in ((dispatches.c.warehouse_id, "outgoing_qty"),
                        (dispatches.c.to_warehouse_id, "incoming_qty")):
        stmt = narrow(
            select(wh_col, dispatch_lines.c.item_id, func.sum(dispatch_lines.c.quantity))
            .select_from(road)
            .where(dispatches.c.status.in_(_ON_THE_ROAD)),
            wh_col, dispatch_lines.c.item_id,
        ).group_by(wh_col, dispatch_lines.c.item_id)
        add((await db.execute(stmt)).all(), key)
    return out


async def _fill_uom_names(db: AsyncSession, rows) -> None:
    """Attach the readable UOM name to rows that carry a snapshot `uom_code`.

    The code is the identity the whole system is keyed on — stk_balance, stk_ledger,
    every PO/GRN line and every export snapshot it — so it can never be renamed to
    tidy up a display. The six oldest masters happen to carry their prefix inside the
    code (`UOM-GMS`, `UOM-L`, `UOM-NOS`) while everything created since is clean
    (`PCS`, `MTR`), which is why one grid printed "12 UOM-GMS" and the next "12 PCS".
    One lookup per page resolves the name; the code goes out unchanged beside it, and
    a code with no master row simply has no name and the screen falls back to it.
    """
    codes = {r.uom_code for r in rows if getattr(r, "uom_code", None)}
    if not codes:
        return
    names = dict((await db.execute(
        select(Uom.code, Uom.name).where(Uom.code.in_(codes))
    )).all())
    for r in rows:
        r.uom_name = names.get(r.uom_code)


async def stock_summary(db: AsyncSession, item_id: int | None = None,
                        warehouse_id: int | None = None, project_id: int | None = None,
                        bin_id: int | None = None, search: str | None = None,
                        category_id: int | None = None, batch_no: str | None = None,
                        include_zero: bool = False, expiring_in_days: int | None = None,
                        expiry_status: str | None = None, expiry_from: date | None = None,
                        expiry_to: date | None = None,
                        expired_in_last_days: int | None = None,
                        below_reorder: bool = False, *,
                        stock_view: str | None = None, user=None,
                        brand_ids: str | None = None) -> dict:
    """The four tiles above the stock balance grid, counted over every matching row.

    Same filters as `list_stock`, no LIMIT. The browser cannot do this: it only ever
    holds one page, so "Stock lines 20 / Items 11" was really "rows on this page".
    """
    if stock_view == "zero":
        zero_items, _ = await _zero_stock_items_query(
            db, item_id=item_id, warehouse_id=warehouse_id, project_id=project_id,
            search=search, category_id=category_id, below_reorder=below_reorder, user=user)
        zero_rows = zero_items.subquery()
        count = int(await db.scalar(select(func.count()).select_from(zero_rows)) or 0)
        below = int(await db.scalar(
            select(func.count()).select_from(zero_rows)
            .where(zero_rows.c.reorder_level > 0)
        ) or 0)
        reorder_configured = bool(await db.scalar(
            select(func.count()).select_from(Item).where(Item.reorder_level > 0).limit(1)
        ))
        return {
            "stock_lines": count, "distinct_items": count, "total_qty": 0,
            "total_value": 0, "expiring_30_days": 0, "below_reorder": below,
            "reorder_configured": reorder_configured,
        }

    stmt = await _stock_query(
        db, item_id, warehouse_id, project_id, bin_id, search, category_id, batch_no,
        include_zero, expiring_in_days, expiry_status, expiry_from, expiry_to,
        expired_in_last_days, below_reorder, stock_view=stock_view, user=user,
        brand_ids=brand_filter(brand_ids),
    )
    rows = stmt.subquery()
    today_date = utcnow().date()
    totals = (await db.execute(
        select(
            func.count(rows.c.id),
            func.count(func.distinct(rows.c.item_id)),
            # On hand, including what is reserved — the same figure Stocking Points
            # puts on its "Stock on hand" card, so the two screens can be read against
            # each other. Without it this screen had no quantity at all and the only
            # comparable number was a row count.
            func.coalesce(func.sum(rows.c.total_qty), 0),
            # Same formula as Inventory > Overview and the warehouse dashboard.
            # The join is OUTER so a balance row whose item is missing still counts
            # in the two counts either side of it.
            costed_value_sum(rows.c.total_qty, rows.c.valuation_rate,
                             Item.purchase_price),
            # MySQL has no FILTER clause, so the window is a CASE inside the SUM.
            func.coalesce(func.sum(case((and_(
                rows.c.expiry_date.isnot(None),
                rows.c.expiry_date >= today_date,
                rows.c.expiry_date <= today_date + timedelta(days=30),
            ), 1), else_=0)), 0),
        )
        .select_from(rows)
        .outerjoin(Item, Item.id == rows.c.item_id)
    )).one()

    # "Below reorder" compares stk_balance against mst_items.reorder_level, which is
    # in another table — a join here rather than the per-page fixup list_stock does.
    below = int(await db.scalar(
        select(func.count())
        .select_from(rows)
        .join(Item, Item.id == rows.c.item_id)
        .where(Item.reorder_level > 0, rows.c.available_qty < Item.reorder_level)
    ) or 0)

    # Is the answer above meaningful at all? "Below reorder: 0" is indistinguishable
    # from "no item in the master has a reorder level", and today every one of them is
    # 0 — so the tile reported healthy stock over a question nobody had answered. The
    # screen hides the tile and the filter when this is false rather than printing a
    # reassuring zero.
    reorder_configured = bool(await db.scalar(
        select(func.count()).select_from(Item).where(Item.reorder_level > 0).limit(1)
    ))

    # The pipeline over the same points. Narrowed to the one warehouse/item filtered
    # on, else to what this login may see (None = everywhere).
    visible = await _warehouse_ids_for_user(db, user)
    pipeline_wh = ({warehouse_id} if warehouse_id else visible)
    pipeline = await stock_pipeline(
        db, warehouse_ids=pipeline_wh, item_ids={item_id} if item_id else None)
    pipeline_totals = {
        key: float(sum((v[key] for v in pipeline.values()), Decimal("0")))
        for key in ("issued_pending_qty", "outgoing_qty", "incoming_qty")
    }

    return {
        **pipeline_totals,
        "stock_lines": int(totals[0] or 0),
        "distinct_items": int(totals[1] or 0),
        "total_qty": float(totals[2] or 0),
        "total_value": float(totals[3] or 0),
        "expiring_30_days": int(totals[4] or 0),
        "below_reorder": below,
        "reorder_configured": reorder_configured,
    }


async def _movement_query(db: AsyncSession, item_id: int | None = None,
                          warehouse_id: int | None = None, direction: str | None = None,
                          ref_type: str | None = None, search: str | None = None,
                          date_from: date | None = None, date_to: date | None = None,
                          user=None, brand_ids: str | None = None):
    """The stock ledger's filters. Same story as `_stock_query` — one WHERE clause,
    shared by the page and by the totals above it."""
    brands = brand_filter(brand_ids)
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    stmt = _apply_warehouse_scope(
        select(StockMovement), StockMovement.warehouse_id, warehouse_ids,
    )
    floor_locations = await locations.floor_location_ids_for_user(db, user)
    if floor_locations is not None:
        stmt = stmt.where(StockMovement.bin_id.in_(floor_locations))
    if item_id is not None:
        stmt = stmt.where(StockMovement.item_id == item_id)
    if brands:
        # Which brand MOVED — written on the ledger row by `move_stock` (2026-10-23).
        stmt = stmt.where(StockMovement.brand_id.in_(brands))
    if direction:
        stmt = stmt.where(StockMovement.direction == direction)
    if ref_type:
        stmt = stmt.where(StockMovement.ref_type == ref_type)
    if date_from is not None:
        stmt = stmt.where(StockMovement.txn_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(StockMovement.txn_date < date_to + timedelta(days=1))
    if search:
        like = f"%{search}%"
        stmt = stmt.where(or_(
            StockMovement.item_code.like(like), StockMovement.item_name.like(like),
            StockMovement.ref_no.like(like), StockMovement.batch_no.like(like),
            # A serial or IMEI off a label is the one thing a store user has in hand
            # when they come to the ledger asking "where did THIS unit go". JSON list,
            # so it is matched as text — same as stk_balance.serial_number.
            cast(StockMovement.serial_numbers, String).like(like),
        ))
    return stmt


async def list_movements(db: AsyncSession, params: PageParams,
                         item_id: int | None = None, warehouse_id: int | None = None,
                         direction: str | None = None, ref_type: str | None = None,
                         search: str | None = None, date_from: date | None = None,
                         date_to: date | None = None, user=None,
                         brand_ids: str | None = None) -> dict:
    """The stock ledger."""
    stmt = await _movement_query(db, item_id, warehouse_id, direction, ref_type,
                                 search, date_from, date_to, user=user,
                                 brand_ids=brand_ids)
    # BY `id`, NEVER by `created_at`. Two independent reasons, and the first one is not
    # what it looks like:
    #
    # 1. `ORDER BY created_at DESC` raised MySQL 1038, "Out of sort memory", and took
    #    the whole screen out with a 500. NOT because the table is big — it held 333
    #    rows when this was first hit. `stk_ledger.serial_numbers` is a JSON column,
    #    MySQL sizes a filesort record by each column's MAXIMUM width, and a JSON
    #    column's maximum is enormous, so ONE sort record can exceed the default
    #    256 KB `sort_buffer_size`. Row count never enters into it. Any `SELECT *`
    #    ordered on a non-indexed column of a JSON-bearing table does this, and
    #    twenty-five tables here carry one.
    # 2. `created_at` is not unique — 333 rows share 168 distinct values, because a
    #    posting writes its whole ledger batch in one transaction. Ordering on it
    #    alone leaves the order of a tie undefined between one page and the next, so
    #    rows can repeat on page 2 or be skipped entirely.
    #
    # The primary key answers both: it is the insert order (verified: zero rows where
    # a higher id carries an earlier `created_at`), it is unique, and reading it
    # backwards is an index scan with no sort at all.
    page = await paginate(db, stmt.order_by(StockMovement.id.desc()), params)

    # The asset / consumable code is generated at putaway and lives on the balance row,
    # not on the ledger. One lookup per page keyed the same way stk_balance is keyed,
    # so a movement shows the code of the exact lot it touched rather than any code
    # the item has ever carried. Rows whose lot has since been emptied and removed
    # simply show nothing — the movement itself is still the record.
    keys = {(r.item_id, r.warehouse_id, r.bin_id, r.batch_id, r.project_id)
            for r in page["items"]}
    codes: dict[tuple, tuple] = {}
    if keys:
        lots = (await db.execute(
            select(Stock.item_id, Stock.warehouse_id, Stock.bin_id, Stock.batch_id,
                   Stock.project_id, Stock.asset_code, Stock.consumable_code,
                   Stock.serial_number)
            .where(Stock.item_id.in_({k[0] for k in keys}),
                   Stock.warehouse_id.in_({k[1] for k in keys}))
        )).all()
        codes = {(l[0], l[1], l[2], l[3], l[4]): (l[5], l[6], l[7]) for l in lots}
    # Which of these items actually carries a serial. `whs_serial_numbers.serial_number`
    # is NOT NULL and UNIQUE, so putaway writes the minted asset / consumable code into
    # it for an item that has no real serial of its own — and that same string then
    # travelled into `stk_ledger.serial_numbers` and surfaced under "Serial / IMEI".
    # Same rule the warehouse applies in `serial_summary`: only a serial-tracked item
    # has serials; for every other item the string IS the unit code and belongs in the
    # asset or the consumable column, which is where it is put below.
    flags = {}
    if keys:
        flags = {r[0]: (bool(r[1]), bool(r[2])) for r in (await db.execute(
            select(Item.id, Item.is_serial_tracked, Item.is_asset)
            .where(Item.id.in_({k[0] for k in keys}))
        )).all()}

    for row in page["items"]:
        asset, consumable, serial = codes.get(
            (row.item_id, row.warehouse_id, row.bin_id, row.batch_id, row.project_id),
            (None, None, None))
        row.asset_code = asset
        row.consumable_code = consumable
        # Ledger rows written before serial_numbers was mapped carry NULL; the lot's
        # own serial is the best answer available for those.
        units = row.serial_numbers or serial
        # Unknown item (deleted master) keeps the old behaviour rather than silently
        # re-filing somebody's serials as consumable codes.
        serial_tracked, is_asset = flags.get(row.item_id, (True, False))
        
        # Ensure units is a list if it's not None, so Pydantic doesn't crash
        # and so we can join it correctly.
        if units is not None:
            if isinstance(units, (str, int, float, bool)):
                units = [str(units)]
            elif isinstance(units, list):
                units = [str(u) for u in units if u is not None]
            else:
                try:
                    units = [str(u) for u in units if u is not None]
                except TypeError:
                    units = [str(units)]
                    
        if serial_tracked:
            row.serial_numbers = units
        else:
            # NOT a serial: the string IS the unit's minted code, so it belongs in the
            # asset / consumable column and never under Serial / IMEI.
            #
            # As a LIST (2026-09-05). This joined them into one comma-separated string,
            # which cost the screen the only thing that made the column useful: a code
            # cell renders its interactive list — every unit, with copy — off an array,
            # and falls back to flat truncated text when it has only a string. A GRN of
            # 400 consumables therefore arrived as one unreadable line nobody could
            # click or copy a single code out of. `unit_codes` carries the array;
            # `asset_code` / `consumable_code` keep naming ONE code, as their names say,
            # so nothing already reading them changed meaning.
            row.serial_numbers = None
            row.unit_codes = units or None
            code = units[0] if units else None
            if is_asset:
                row.asset_code = code or asset
            else:
                row.consumable_code = code or consumable
    # Which brand moved (2026-12-13): three small lookups for the page, never per row.
    await fill_combination_names(db, page["items"])
    return page


async def movement_summary(db: AsyncSession, item_id: int | None = None,
                           warehouse_id: int | None = None, direction: str | None = None,
                           ref_type: str | None = None, search: str | None = None,
                           date_from: date | None = None, date_to: date | None = None,
                           user=None, brand_ids: str | None = None) -> dict:
    """Movements / total in / total out over the whole filtered ledger, not one page."""
    stmt = await _movement_query(db, item_id, warehouse_id, direction, ref_type,
                                 search, date_from, date_to, user=user,
                                 brand_ids=brand_ids)
    rows = stmt.subquery()
    in_qty = func.sum(case((rows.c.direction == StockDirection.IN.value, rows.c.quantity), else_=0))
    out_qty = func.sum(case((rows.c.direction == StockDirection.OUT.value, rows.c.quantity), else_=0))
    totals = (await db.execute(
        select(func.count(rows.c.id), func.coalesce(in_qty, 0), func.coalesce(out_qty, 0))
    )).one()
    return {
        "movements": int(totals[0] or 0),
        "total_in": float(totals[1] or 0),
        "total_out": float(totals[2] or 0),
    }


# ---------------- Material Request ----------------

async def get_mr(db: AsyncSession, mr_id: int, user=None) -> MaterialRequest:
    mr = (await db.execute(
        select(MaterialRequest).where(
            MaterialRequest.id == mr_id,
            # Same scope the list applies. A document hidden from the list must
            # not be readable by putting its id in the URL.
            await scope_condition(
                db, user,
                owner_col=MaterialRequest.requested_by_id,
                project_col=MaterialRequest.project_id,
            ) if user is not None else true(),
        )
    )).scalar_one_or_none()
    if not mr:
        raise NotFoundError(f"Material request {mr_id} not found")
    await _attach_mr_with(db, [mr])
    # The RUNG the request is sitting on, not the person holding it. A name answers
    # "who signs next"; the screen's badge asks "where is this", and the ladder rung is
    # what an approver recognises across five regions holding the same post. Read off
    # the frozen `resolved_chain` — the same link the indent journey names its stages
    # from — so a ladder edited today never renames a document already in approval.
    mr.current_stage_name = None
    if mr.status == MRStatus.PENDING_APPROVAL.value:
        instance = await engine_instance_for(db, DocType.MR.value, mr.id)
        chain = (instance.resolved_chain or []) if instance is not None else []
        index = ((instance.current_sequence or 1) - 1) if instance is not None else -1
        link = chain[index] if 0 <= index < len(chain) else None
        if isinstance(link, dict):
            mr.current_stage_name = link.get("role_name") or link.get("position_name")
        # Same question `engine.act` asks before it accepts a decision, asked early so
        # the screen can decline to offer a button it would refuse. Only ever computed
        # while the request IS in approval — there is no turn to be yours otherwise.
        if user is not None:
            mr.can_act = await engine.can_act_now(db, DocType.MR.value, mr.id, user)

    # Sent back: who it went to, by whom and why, and whether this login resubmits it.
    mr.correction = None
    mr.can_resubmit_correction = False
    mr.can_edit_correction = False
    mr.can_pass_correction_down = False
    if mr.status == MRStatus.RETURNED_FOR_CORRECTION.value:
        state = await engine.get_correction_state(db, DocType.MR.value, mr.id)
        if state:
            mr.correction = {
                "owner_name": state.get("correction_owner_name"),
                "returned_by_name": state.get("returned_by_name"),
                "returned_from_stage": state.get("returned_from_stage"),
                "returned_at": state.get("returned_at"),
                "reason": state.get("correction_comment"),
            }
            mr.can_resubmit_correction = bool(
                user is not None
                and int(state.get("correction_owner_employee_id") or 0) == int(user.id))
            # Back at the first rung means it is with whoever raised it: only then may
            # it be edited. An approver holding it resubmits or passes it further down.
            at_raiser = int(state.get("returned_from_sequence") or 0) <= 1
            mr.can_edit_correction = mr.can_resubmit_correction and at_raiser
            mr.can_pass_correction_down = mr.can_resubmit_correction and not at_raiser

    if mr.status == MRStatus.APPROVED.value:
        claimed = await db.execute(text(
            "SELECT 1 FROM pro_requisition_sources s "
            "JOIN pro_requisitions r ON r.id = s.requisition_id "
            "WHERE s.mr_id = :mr_id AND r.status != 'CANCELLED' "
            "UNION "
            "SELECT 1 FROM pro_requisitions "
            "WHERE source_mr_id = :mr_id AND status != 'CANCELLED'"
        ), {"mr_id": mr.id})
        mr.has_requisition = claimed.first() is not None

    return mr


async def mark_mrs_received(db: AsyncSession,
                            receipts: dict[int, Decimal],
                            on_approved=None) -> list[int]:
    """Close every material request whose goods have now reached stock.

    `on_approved` is accepted and IGNORED. It used to carry the warehouse's fulfilment
    handoff down into the allocation this receipt reopened; allocations are terminal
    since 2026-08-21 and nothing is reopened here. The parameter stays so the two
    callers that pass it keep working — dropping it is a separate tidy-up, not part of
    this change.

    `receipts` is the CUMULATIVE accepted quantity per INDENT LINE, worked out by the
    module that owns the receipt — inventory cannot read a GRN (rule 5), and the caller
    already holds the join. A request is only closed when every one of its lines is
    covered: a part delivery leaves it open, because the rest is still on order.

    Why it exists: "on order" is subtracted from what an indent still owes, so a
    request that stays open forever makes its own shortfall unallocatable — the stock
    arrives, and the indent that asked for it is refused a second allocation because
    the system still believes the goods are coming.

    No permission of its own: it is a consequence of the receipt the caller was already
    entitled to record, and it changes no approval — the request was approved long ago
    and RECEIVED is where an ORDERED one ends.
    """
    if not receipts:
        return []
    mr_ids = (await db.execute(
        select(MaterialRequestItem.mr_id)
        .where(MaterialRequestItem.indent_item_id.in_(list(receipts)))
        .distinct()
    )).scalars().all()
    if not mr_ids:
        return []
    closed: list[int] = []
    for mr in (await db.execute(
        select(MaterialRequest)
        .options(selectinload(MaterialRequest.items))
        .where(
            MaterialRequest.id.in_(mr_ids),
            MaterialRequest.status.in_([
                MRStatus.APPROVED.value, MRStatus.ORDERED.value,
                MRStatus.PENDING_APPROVAL.value, MRStatus.DRAFT.value,
            ]),
        )
    )).scalars().unique().all():
        # Per line first: a request delivered in parts stays open, but the lines that
        # did arrive must stop counting as on order (`received_quantity`).
        for line in mr.items:
            if line.indent_item_id in receipts:
                line.received_quantity = min(
                    _d(receipts[line.indent_item_id]), _d(line.quantity))
        covered = all(
            _d(receipts.get(line.indent_item_id or 0, 0)) >= _d(line.quantity)
            for line in mr.items
        )
        if covered and mr.items:
            mr.status = MRStatus.RECEIVED.value
            closed.append(mr.id)
            # Closing the request is the whole job now. It used to also hand the
            # allocation that raised it back to an approver; a signed allocation is
            # terminal since 2026-08-21, and settling the MR is precisely what stops
            # `has_remainder` counting this quantity as still on order — which is what
            # brings the indent back to the fulfilment desk by itself.
    return closed


# Requisitions that no longer carry an MR's demand: a rejected or cancelled one lets
# the MR go back to waiting, so it must not be named as where the MR is.
_DEAD_REQUISITION_STATUSES = (RequisitionStatus.REJECTED.value,
                              RequisitionStatus.CANCELLED.value)


def mr_with(status: str, *, pending: list[str] | None = None,
            approver: str | None = None, raiser: str | None = None,
            requisitions: list[str] | None = None) -> tuple[str, str | None]:
    """WHERE a material request is, as (who, what is happening) — SCM_0155.

    The register's "With" column read `current_approver_name`, a snapshot that exists
    only while a request is in approval and is cleared the moment it is approved, so
    every request past approval — the ones procurement is actually working — read
    "—". This answers for every status, in the words the desk uses:

        PENDING_APPROVAL   "Anita Rao"     · "Waiting for approval"
        APPROVED           "Procurement"   · "On REQ0012" / "Waiting for a requisition"
        ORDERED            "Procurement"   · "Ordered · REQ0012"
        RECEIVED           "Completed"     · "Goods received"

    Pure: the caller reads the approval queue and the requisitions, once per page.
    """
    names = ", ".join(pending or []) or approver
    reqs = ", ".join(requisitions or [])
    if status == MRStatus.DRAFT.value:
        return raiser or "Raiser", "Draft — not sent yet"
    if status == MRStatus.PENDING_APPROVAL.value:
        return names or "Approver", "Waiting for approval"
    if status == MRStatus.RETURNED_FOR_CORRECTION.value:
        return approver or raiser or "Raiser", "Sent back for a fix"
    if status == MRStatus.APPROVED.value:
        return "Procurement", (f"On {reqs}" if reqs else "Waiting for a requisition")
    if status == MRStatus.ORDERED.value:
        return "Procurement", (f"Ordered · {reqs}" if reqs else "Ordered")
    if status == MRStatus.RECEIVED.value:
        return "Completed", "Goods received"
    if status == MRStatus.REJECTED.value:
        return "—", "Rejected"
    if status == MRStatus.CANCELLED.value:
        return "—", "Cancelled"
    return names or "—", None


async def _attach_mr_with(db: AsyncSession, rows) -> None:
    """`mr_with` for a screenful, in two reads: the live approval queue (the engine's
    batch call, never one query per row) and the requisitions each MR feeds.

    Procurement sits AFTER inventory in the chain (rule 5), so its tables are read by
    raw SQL, the way this module already reads `ind_indent_items`. Both doors are
    read: `pro_requisition_sources` (an MR folded into a requisition with others) and
    the older one-to-one `pro_requisitions.source_mr_id`.
    """
    rows = list(rows or [])
    if not rows:
        return
    ids = [row.id for row in rows]
    waiting = await engine.pending_approver_names(db, DocType.MR.value, ids)
    feeds: dict[int, list[str]] = {}
    params = {"ids": ids, "dead": list(_DEAD_REQUISITION_STATUSES)}
    for sql in (
        "SELECT s.mr_id AS mr_id, r.req_no AS req_no FROM pro_requisition_sources s "
        "JOIN pro_requisitions r ON r.id = s.requisition_id "
        "WHERE s.mr_id IN :ids AND r.status NOT IN :dead",
        "SELECT r.source_mr_id AS mr_id, r.req_no AS req_no FROM pro_requisitions r "
        "WHERE r.source_mr_id IN :ids AND r.status NOT IN :dead",
    ):
        for row in (await db.execute(text(sql).bindparams(
                bindparam("ids", expanding=True), bindparam("dead", expanding=True)),
                params)).mappings().all():
            names = feeds.setdefault(int(row["mr_id"]), [])
            if row["req_no"] and row["req_no"] not in names:
                names.append(row["req_no"])
    for row in rows:
        row.with_text, row.with_note = mr_with(
            row.status, pending=waiting.get(row.id), approver=row.current_approver_name,
            raiser=row.requested_by_name, requisitions=feeds.get(row.id))


async def list_mrs(db: AsyncSession, params: PageParams, status: str | None = None,
                   indent_id: int | None = None, user=None) -> dict:
    stmt = select(MaterialRequest)
    if user is not None:
        stmt = stmt.where(await scope_condition(
            db, user,
            owner_col=MaterialRequest.requested_by_id,
            project_col=MaterialRequest.project_id,
        ))
    if status:
        stmt = stmt.where(MaterialRequest.status == status)
    if indent_id is not None:
        stmt = stmt.where(MaterialRequest.indent_id == indent_id)
    page = await paginate(db, stmt.order_by(MaterialRequest.created_at.desc()), params)
    await _attach_mr_with(db, page.get("items"))
    return page


async def create_mr_from_shortfall(db: AsyncSession, indent_id: int | None,
                                   indent_no: str | None, shortfalls: list[dict],
                                   user, ctx: dict | None = None) -> MaterialRequest:
    """One MR carrying every line an indent could not fill from stock.

    One document, not one per line: procurement buys against a request, and five
    separate MRs for one indent would be five RFQs for the same delivery.
    """
    if not shortfalls:
        raise ValidationError("A material request needs at least one short line")

    ctx = ctx or {}
    if indent_id is not None:
        # FIXED 2026-08-21 — deduplicate per indent LINE, not per indent.
        #
        # This used to return the first non-rejected MR on the indent and drop the
        # shortfall on the floor. That was survivable while an indent raised its
        # shortage once; it is not now. An indent is served in ROUNDS — allocate what
        # the shelf holds, buy the rest, allocate again when it lands — and a shortage
        # discovered in a LATER round is a different shortage. Ask for 100, hold 30,
        # buy 70, take delivery of only 40: the remaining 30 is short again, this
        # found the first MR (RECEIVED, closed, already delivered against) and returned
        # it, so nothing was ever bought for those 30. The indent then sat on the
        # fulfilment desk owed 30 with no purchase behind it — exactly the shape of the
        # two other "owed with nothing on order" defects.
        #
        # An indent line that ALREADY has a live or delivered request is still a
        # duplicate and is still dropped; only the lines nothing has been raised for
        # reach a new document. Rejected requests do not count as covering anything —
        # that shortage was refused, not bought.
        wanted = {s.get("indent_item_id") for s in shortfalls if s.get("indent_item_id")}
        already = set((await db.execute(
            select(MaterialRequestItem.indent_item_id)
            .join(MaterialRequest, MaterialRequest.id == MaterialRequestItem.mr_id)
            .where(
                MaterialRequest.indent_id == indent_id,
                MaterialRequest.status != MRStatus.REJECTED.value,
                MaterialRequestItem.indent_item_id.in_(wanted or {0}),
            )
        )).scalars().all())
        outstanding = [s for s in shortfalls
                       if s.get("indent_item_id") not in already]
        if not outstanding:
            # Every short line is already on a request — a replayed approval, or the
            # same shortage reaching this twice. Hand back the document that carries
            # them rather than writing a second one for the same demand.
            existing = (await db.execute(
                select(MaterialRequest).where(
                    MaterialRequest.indent_id == indent_id,
                    MaterialRequest.status != MRStatus.REJECTED.value,
                ).order_by(MaterialRequest.id)
            )).scalars().first()
            if existing is not None:
                return existing
        shortfalls = outstanding or shortfalls

    return await _raise_mr(db, indent_id, indent_no, shortfalls, user, ctx)


async def _indent_line_combinations(db: AsyncSession, ids: list) -> dict[int, dict]:
    """`{indent_item_id: combination columns}` off `ind_indent_items`."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return {}
    rows = (await db.execute(text(
        "SELECT id, brand_id, variant_id, model_id, brand_name, variant_name, model_name, "
        "combination_any FROM ind_indent_items WHERE id IN :ids"
    ).bindparams(bindparam("ids", expanding=True)), {"ids": ids})).mappings().all()
    return {r["id"]: combinations.carry(dict(r)) for r in rows}


async def _raise_mr(db: AsyncSession, indent_id: int | None, indent_no: str | None,
                    lines: list[dict], user, ctx: dict) -> MaterialRequest:
    """Write one material request and put it into approval.

    The single writer, shared by the automatic shortfall path above and the manual
    one below. Both doors have to produce the SAME document — same numbering, same
    `engine.start` on DocType.MR, same status arithmetic, same audit row — or
    `act_on_mr` is approving two different shapes and the ladder only governs one
    of them.
    """
    from app.platform.doc_numbering import scope as org_scope
    # A direct request's number follows its number card (2026-11-12): `number_args`
    # is what `create_mr_manual` resolved from the selection. Everything else keeps the
    # numbering it always had.
    mr = MaterialRequest(
        mr_no=await next_number(db, "mr", **(ctx.get("number_args")
                                             or {"project": ctx.get("project_name")})),
        mr_date=utcnow().date(),
        indent_id=indent_id, indent_no=indent_no,
        requested_by_id=getattr(user, "id", None),
        requested_by_name=getattr(user, "full_name", None),
        department_id=ctx.get("department_id"),
        department_name=ctx.get("department_name"),
        facility_id=ctx.get("facility_id"),
        project_id=ctx.get("project_id"),
        project_name=ctx.get("project_name"),
        status=MRStatus.DRAFT.value,
        priority=ctx.get("priority") or Priority.NORMAL.value,
        required_by=ctx.get("required_by"),
        remarks=ctx.get("remarks") or (
            f"Raised automatically for {indent_no}" if indent_no else None),
    )
    if ctx.get("org_scope"):
        org_scope.stamp_with_project(mr, ctx["org_scope"])
    db.add(mr)
    await db.flush()

    # Each line buys the combination its indent line asked for (2026-10-23). Read off
    # the indent line by raw SQL — inventory may not import indents (rule 5).
    asked = await _indent_line_combinations(
        db, [line.get("indent_item_id") for line in lines if line.get("indent_item_id")])
    for line_no, line in enumerate(lines, start=1):
        combo = (combinations.carry(line) if line.get("brand_id") or line.get("combination_any")
                 else asked.get(line.get("indent_item_id"), {}))
        db.add(MaterialRequestItem(
            mr_id=mr.id, line_no=line_no, item_id=line["item_id"],
            item_code=line.get("item_code"), item_name=line.get("item_name"),
            uom_code=line.get("uom_code"), quantity=_d(line["quantity"]),
            # The ceiling (2026-11-03): an MR is submitted the moment it is raised, so
            # what it asks for now is the most any later change may leave it at.
            requested_quantity=_d(line["quantity"]),
            project_id=line.get("project_id") or NO_PROJECT,
            indent_item_id=line.get("indent_item_id"),
            **combo,
        ))

    # Straight into approval: nobody types an auto-raised MR, so leaving it in DRAFT
    # would strand it waiting for a human to press submit.
    instance = await engine.start(
        db, doc_type=DocType.MR.value, doc_id=mr.id,
        context={
            "doc_no": mr.mr_no,
            "doc_summary": f"Material request {mr.mr_no}",
            "department_id": mr.department_id,
            # The indent's project, carried down through the allocation: the MR ladder
            # belongs to the project being served, not to whoever approved the
            # allocation that raised it.
            "project_id": mr.project_id,
            "requester_position_id": ctx.get("requester_position_id"),
            "total_quantity": float(sum(_d(s["quantity"]) for s in lines)),
        },
        user=user,
    )
    # The ladder can finish at submit. Recording PENDING_APPROVAL anyway would leave
    # the MR waiting for an approval that already happened and no pending row to make
    # it happen — the same divergence that stranded the allocations.
    if instance.status == InstanceStatus.APPROVED.value:
        mr.status = MRStatus.APPROVED.value
        mr.approved_at = utcnow()
        mr.current_approver_name = None
    else:
        mr.status = MRStatus.PENDING_APPROVAL.value
        await _refresh_mr_approver(db, mr)
    await write_audit(
        db, entity="inv_material_requests", entity_id=mr.id, entity_no=mr.mr_no,
        action=AuditAction.CREATE, actor=user,
        after={"status": mr.status, "indent_no": indent_no, "lines": len(lines)},
        summary=f"Material request raised for {indent_no or 'manual entry'}",
    )
    await rules.safe_fire(
        db,
        "MR_RAISED",
        {
            "mr_id": mr.id,
            "indent_id": indent_id,
            "quantity": float(sum(_d(s["quantity"]) for s in lines)),
            "department_id": mr.department_id,
        },
        doc_type=DocType.MR.value,
        doc_id=mr.id,
    )
    await db.flush()
    return mr


async def _project_name_of(db: AsyncSession, project_id: int | None) -> str | None:
    """The master's name for a project id, or None. Read rather than snapshotted from
    the caller so the id and the name on a document can never disagree."""
    if not project_id or project_id == NO_PROJECT:
        return None
    row = await db.get(Project, project_id)
    return row.name if row else None


async def _indent_project_id(db: AsyncSession, indent_id: int | None) -> int | None:
    """The project an indent is serving, as INVENTORY already holds it.

    Read off `inv_allocation_items` and never off the indent header: indents sit AFTER
    inventory in the import chain (rule 5) and this module may not reach them. The
    allocation is inventory's own mirror of the indent, written when it arrived here.

    Returns None for an indent that has not been allocated yet — which is exactly the
    case `create_mr_manual` falls back for.
    """
    if indent_id is None:
        return None
    return await db.scalar(
        select(AllocationItem.project_id)
        .join(Allocation, Allocation.id == AllocationItem.allocation_id)
        .where(Allocation.indent_id == indent_id,
               AllocationItem.project_id.isnot(None),
               AllocationItem.project_id != NO_PROJECT)
        .order_by(AllocationItem.id)
        .limit(1)
    )


async def create_mr_manual(db: AsyncSession, data: dict, user) -> MaterialRequest:
    """Raise a material request by hand — the allocation screen's per-line button and
    the Create button on the Material Requests screen both land here.

    Exists because the only way to raise an MR used to be the automatic shortfall on
    an allocation, and that fires on what is on the shelf ANYWHERE. Stock sitting in
    LIP points counts as available, so a line the warehouse cannot actually serve was
    never short and never reached procurement, and there was no other door to knock on.

    Deduped per ITEM rather than per indent. The automatic path keeps one MR per
    indent because it writes every short line at once; a person raising one line at a
    time is not replaying that, so the rule that matters here is the one that stops
    the same material being bought twice. Raising against an item already sitting on
    an open request is refused, and named, so the answer is the existing document
    rather than a second RFQ for the same delivery.

    A new document every time, never an append: the first request is already in front
    of an approver, and adding lines underneath them would change what they are
    signing after they were asked. Quantities on a pending MR are changed by the
    approver, through `revise_mr_items`, which is gated on approve for that reason.
    """
    lines = data.get("items") or []
    if not lines:
        raise ValidationError("A material request needs at least one line")

    indent_id = data.get("indent_id")
    indent_no = data.get("indent_no")

    # The indent belongs to another module, so its header is never read from here
    # (rule 5). Everything an MR needs about it is already mirrored on inventory's own
    # allocation row, which is written when the indent reaches this module.
    allocation = None
    if indent_id is not None:
        allocation = (await db.execute(
            select(Allocation)
            .where(Allocation.indent_id == indent_id)
            .order_by(Allocation.id.desc())
        )).scalars().first()
        if allocation is not None:
            indent_no = indent_no or allocation.indent_no

        claimed = (await db.execute(
            select(MaterialRequest.mr_no, MaterialRequestItem.item_id)
            .join(MaterialRequestItem,
                  MaterialRequestItem.mr_id == MaterialRequest.id)
            .where(MaterialRequest.indent_id == indent_id,
                   # SCM_0157: a request whose goods have ARRIVED (or that was
                   # refused or withdrawn) no longer claims the item. An indent served
                   # in rounds meets a second shortage of the same item after the
                   # first delivery; refusing it left "Raise MR" unable to do anything.
                   MaterialRequest.status.notin_((MRStatus.REJECTED.value,
                                                  MRStatus.RECEIVED.value,
                                                  MRStatus.CANCELLED.value)))
        )).all()
        already = {item_id: mr_no for mr_no, item_id in claimed}
        clash = [already[line["item_id"]] for line in lines
                 if line["item_id"] in already]
        if clash:
            raise ValidationError(
                f"Already requested on {', '.join(sorted(set(clash)))}. "
                "Change the quantity there rather than raising a second request."
            )

    # FIXED 2026-08-22 — this was `getattr(user, "project_id", None)` alone, so a
    # request raised off the allocation screen was filed under whichever project the
    # STOREKEEPER's own HCM post belongs to instead of the one the indent is serving.
    # BHS/104/2026-27/IND0007 (project 104-MMU) raised BHS/SUP/2026-27/MR0002 under
    # SUPPLY CHAIN MANAGEMENT because that is where the approving inventory manager
    # sits. The project is not cosmetic: it feeds {PROJECT} in the document number and
    # is inherited by the requisition raised behind it, so a wrong one opens a running
    # counter under the wrong project and lands the spend on the wrong cost centre.
    #
    # The automatic shortfall path never had this — `act_on_allocation` hands it the
    # indent's project — and only this door was guessing. Three sources, narrowest
    # first: the lines, which the allocation screen stamps with the indent's project
    # (`allocation_proposal` puts it on every one); inventory's own allocation items,
    # which mirror it for an indent already decided; and only then the login, which is
    # the RIGHT answer for a free-standing buy no indent asked for.
    project_id = (
        next((line.get("project_id") for line in lines
              if line.get("project_id") and line.get("project_id") != NO_PROJECT), None)
        or await _indent_project_id(db, indent_id)
        or getattr(user, "project_id", None)
    )
    # Named from the master, so the number and the snapshot cannot disagree. The
    # login's own name stands in only when the project IS the login's and the master
    # has no row for it — a mirror that has not been loaded must not blank the name.
    # The number card on the direct form (2026-11-12): a project picked there is the
    # request's own. An MR raised against an indent keeps the INDENT's project — the
    # card is not on the allocation screen, and the indent already said whose it is.
    if not indent_id and data.get("project_id"):
        project_id = data["project_id"]
    project_name = await _project_name_of(db, project_id)
    if project_name is None and project_id == getattr(user, "project_id", None):
        project_name = getattr(user, "project_name", None)

    # Organisation, project or department, and year → the number. Selected on the
    # card, else the default organisation with the project worked out above. None when
    # there is no organisation to use or nothing to number it under: the request then
    # keeps the numbering it always had rather than being refused.
    from app.platform.doc_numbering import scope as org_scope
    department_only = bool(data.get("org_department_id")) and not data.get("project_id")
    selection = SimpleNamespace(
        organization_id=data.get("organization_id"),
        org_department_id=data.get("org_department_id"),
        project_id=None if department_only else project_id,
        fiscal_year=data.get("fiscal_year"))
    scope = None
    if selection.organization_id or selection.project_id or selection.org_department_id:
        scope = await org_scope.resolve_free(db, selection)
    if scope and department_only:
        # Picked a department, which clears the project on the card: the MR is the
        # department's, not the login's project's.
        project_id, project_name = None, None

    resolved = []
    for line in lines:
        quantity = _d(line.get("quantity"))
        if quantity <= 0:
            raise ValidationError("Every line needs a quantity above zero")
        item = await db.get(Item, line["item_id"])
        if item is None:
            raise NotFoundError(f"Item {line['item_id']} not found")
        resolved.append({
            # FIXED 2026-08-21 — `item` is the MASTER row (`mst_items`), whose columns
            # are `code` and `name`. Reading `item_code`/`item_name` off it raised
            # AttributeError and 500'd every manual material request. The snapshot keys
            # keep the document's own names; only the source attributes were wrong.
            "item_id": item.id, "item_code": item.code,
            "item_name": item.name, "uom_code": item.uom_code,
            "quantity": quantity,
            "project_id": line.get("project_id") or project_id or NO_PROJECT,
            "indent_item_id": line.get("indent_item_id"),
        })

    mr = await _raise_mr(db, indent_id, indent_no, resolved, user, {
        "department_id": (getattr(allocation, "department_id", None)
                          or getattr(user, "department_id", None)),
        "department_name": getattr(user, "department_name", None),
        "project_id": project_id,
        "project_name": project_name,
        "priority": data.get("priority"),
        "required_by": data.get("required_by"),
        "remarks": data.get("remarks"),
        "org_scope": scope,
        "number_args": org_scope.args_of(scope) if scope else None,
        # Same key the automatic path passes, so the ladder resolves the raiser's
        # reporting line identically whichever door the request came through.
        "requester_position_id": getattr(user, "active_position_id", None),
    })
    # `_raise_mr` only flushes: on the automatic path it is one step inside the
    # allocation's transaction. This door is the whole transaction.
    await db.commit()
    # A ladder that resolves to nobody signs the request at submit, so it never passes
    # through `act_on_mr` and would otherwise wait for a buyer to open the Requisitions
    # screen before anything picked it up. Same hook, same guard, after the commit.
    if mr.status == MRStatus.APPROVED.value:
        await hooks.fire_mr_approved(db, mr, user)
    return mr


async def _refresh_mr_approver(db: AsyncSession, mr: MaterialRequest) -> None:
    # Name AND rung, from the engine's one builder — see `current_approver_label`.
    mr.current_approver_name = await engine.current_approver_label(
        db, DocType.MR.value, mr.id)


async def act_on_mr(db: AsyncSession, mr_id: int, action: str, user,
                    comments: str = "") -> MaterialRequest:
    """APPROVE / REJECT. Engine owns the chain; this module owns the status."""
    mr = await get_mr(db, mr_id)
    if mr.status != MRStatus.PENDING_APPROVAL.value:
        raise ValidationError(
            f"Material request is not awaiting approval (status {mr.status})")

    # A rejection ends the request, so the raiser must be told why.
    if action.upper().startswith("REJECT") and not (comments or "").strip():
        raise ValidationError("A reason is required to reject this material request")

    before = mr.status
    instance = await engine.act(
        db, DocType.MR.value, mr.id, action, user, comments,
        context={"doc_no": mr.mr_no, "department_id": mr.department_id},
    )

    if instance.status == InstanceStatus.APPROVED.value:
        mr.status = MRStatus.APPROVED.value
        mr.approved_at = utcnow()
        mr.current_approver_name = None
        await rules.safe_fire(
            db,
            "MR_APPROVED",
            {
                "mr_id": mr.id,
                "indent_id": mr.indent_id,
                "priority": mr.priority,
                "department_id": mr.department_id,
            },
            doc_type=DocType.MR.value,
            doc_id=mr.id,
        )
    elif instance.status == InstanceStatus.REJECTED.value:
        mr.status = MRStatus.REJECTED.value
        mr.current_approver_name = None
    else:
        await _refresh_mr_approver(db, mr)

    await write_audit(
        db, entity="inv_material_requests", entity_id=mr.id, entity_no=mr.mr_no,
        action=AuditAction.UPDATE, actor=user,
        before={"status": before}, after={"status": mr.status},
        summary=f"{action.title()} material request",
    )
    await db.commit()
    await db.refresh(mr)

    # FIXED 2026-08-22 — an approved MR used to sit here until a buyer happened to open
    # the Requisitions screen, because that list is what runs `ensure_mr_drafts`. The
    # draft requisition therefore appeared minutes or hours after the approval, stamped
    # with the moment somebody opened a page and owned by whoever that was — and if no
    # buyer ever opened it, nothing chased the demand at all. Procurement registers
    # itself on ON_MR_APPROVED (see hooks.py) so the draft is raised when the approval
    # happens. `ensure_mr_drafts` stays exactly as it is: it is idempotent, and it is
    # still the net that catches an MR approved while procurement was not registered.
    if mr.status == MRStatus.APPROVED.value:
        await hooks.fire_mr_approved(db, mr, user)
    return mr


async def _mr_correction_state(db: AsyncSession, mr: MaterialRequest, user) -> dict:
    """The correction this login holds on a sent-back MR, or a refusal."""
    if mr.status != MRStatus.RETURNED_FOR_CORRECTION.value:
        raise ValidationError(
            f"Material request is not sent back for correction (status {mr.status})")
    state = await engine.get_correction_state(db, DocType.MR.value, mr.id) or {}
    if int(state.get("correction_owner_employee_id") or 0) != int(user.id):
        raise ValidationError("This material request was not sent back to you")
    return state


async def correct_mr(db: AsyncSession, mr_id: int, data: dict, user) -> MaterialRequest:
    """The raiser's edit of an MR sent back to them: lower or remove lines, priority,
    required-by and remarks. Only once it is back with the raiser (the first rung).

    Since 2026-11-03 a line may come DOWN or stay, never go up, and no item the
    request never asked for may be added (`shared.ceiling`) — the request was signed
    as far as it got for what it asked; more is a new request. Every change is kept
    in `inv_mr_qty_changes`."""
    mr = await get_mr(db, mr_id)
    state = await _mr_correction_state(db, mr, user)
    if int(state.get("returned_from_sequence") or 0) > 1:
        raise ValidationError(
            "Only the raiser can edit a sent-back material request. An approver it was "
            "sent back to can resubmit it or send it further back.")
    lines = data.get("items") or []
    if not lines:
        raise ValidationError("A material request needs at least one line")
    item_ids = [int(line["item_id"]) for line in lines]
    if len(item_ids) != len(set(item_ids)):
        raise ValidationError("The same item is on the request twice - merge the lines")
    items = {row.id: row for row in (await db.execute(
        select(Item).where(Item.id.in_(item_ids)))).scalars().all()}
    by_id = {line.id: line for line in mr.items}
    kept: set[int] = set()
    # What each item was asked for when the request was raised (2026-11-03). A
    # correction may lower a line or take it off; it may not raise one, and it may not
    # bring an item the request never asked for — that is a new material request.
    asked_for = {line.item_id: ceiling.ceiling_of(line.requested_quantity, line.quantity)
                 for line in mr.items}
    position = await _position_name(db, user)
    for line_no, incoming in enumerate(lines, start=1):
        item = items.get(int(incoming["item_id"]))
        if item is None:
            raise ValidationError(f"Unknown item id: {incoming['item_id']}")
        quantity = _d(incoming["quantity"])
        if quantity <= 0:
            raise ValidationError(f"{item.code}: quantity must be more than zero")
        if item.id not in asked_for:
            raise ValidationError(
                f"{item.code}: {mr.mr_no} never asked for this item. A sent-back request "
                "can lower or remove its lines; new demand is a new material request.")
        ceiling.assert_not_raised(quantity, asked_for[item.id],
                                  label=item.code or item.name or "Line",
                                  uom=getattr(item, "uom_code", None))
        line_id = incoming.get("id")
        existing = by_id.get(line_id) if line_id else None
        if line_id and existing is None:
            raise ValidationError(f"Unknown line id {line_id}")
        if existing is not None and existing.item_id != item.id:
            raise ValidationError(
                f"Line {line_no}: the item on a sent-back request cannot be swapped for "
                "another — lower or remove the line, and raise a new request for the other.")
        if existing is not None:
            kept.add(existing.id)
            existing.line_no = line_no
            if existing.requested_quantity is None:
                existing.requested_quantity = _d(existing.quantity)
            if quantity != _d(existing.quantity):
                db.add(_mr_change(mr, existing, existing.quantity, quantity,
                                  stage="CORRECTION", comments=data.get("remarks"),
                                  user=user, position=position))
            existing.quantity = quantity
        else:
            # The same item put back after its line was taken off: held to what the
            # request first asked for it.
            db.add(MaterialRequestItem(
                mr_id=mr.id, line_no=line_no, item_id=item.id, item_code=item.code,
                item_name=item.name, uom_code=getattr(item, "uom_code", None),
                quantity=quantity, requested_quantity=asked_for[item.id],
                project_id=mr.project_id or NO_PROJECT,
            ))
    for line in list(mr.items):
        if line.id not in kept:
            db.add(_mr_change(mr, line, line.quantity, 0, stage="CORRECTION",
                              comments="Line removed", user=user, position=position))
            await db.delete(line)
    if data.get("priority"):
        mr.priority = data["priority"]
    if "required_by" in data:
        mr.required_by = data["required_by"]
    if "remarks" in data:
        mr.remarks = data["remarks"]
    await write_audit(
        db, entity="inv_material_requests", entity_id=mr.id, entity_no=mr.mr_no,
        action=AuditAction.UPDATE, actor=user,
        after={"lines": len(lines), "priority": mr.priority},
        summary="Corrected material request after it was sent back",
    )
    # Expire only the request: `expire_all` also expired `mr.id` and the signed-in
    # employee, and reading either afterwards is a synchronous reload (MissingGreenlet).
    mr_id = mr.id
    await db.commit()
    db.expire(mr)
    return await get_mr(db, mr_id, user=user)


async def pass_mr_correction_down(db: AsyncSession, mr_id: int, comments: str,
                                  user) -> MaterialRequest:
    """An approver an MR was sent back to passes it one rung further down. Reason
    compulsory."""
    reason = (comments or "").strip()
    if not reason:
        raise ValidationError("A reason is required to send this material request back")
    mr = await get_mr(db, mr_id)
    await _mr_correction_state(db, mr, user)
    await engine.pass_correction_down(
        db, DocType.MR.value, mr.id, user, reason, context=_mr_workflow_context(mr))
    correction = await engine.get_correction_state(db, DocType.MR.value, mr.id) or {}
    mr.current_approver_name = correction.get("correction_owner_name")
    await write_audit(
        db, entity="inv_material_requests", entity_id=mr.id, entity_no=mr.mr_no,
        action=AuditAction.UPDATE, actor=user,
        before={"status": mr.status}, after={"status": mr.status},
        summary=f"Sent material request further back to "
                f"{mr.current_approver_name or 'previous approver'}: {reason}",
    )
    owner_id = correction.get("correction_owner_employee_id")
    if owner_id:
        await notifications.notify(
            db, [int(owner_id)], title=f"{mr.mr_no} sent back to you",
            body=f"{user.full_name}: {reason}",
            entity_type="MR", entity_id=mr.id,
            deep_link=f"/inventory/material-requests/{mr.id}")
    await db.commit()
    return await get_mr(db, mr.id)


def _mr_workflow_context(mr: MaterialRequest) -> dict:
    return {"doc_no": mr.mr_no, "department_id": mr.department_id,
            "project_id": mr.project_id}


async def send_back_mr(db: AsyncSession, mr_id: int, comments: str,
                       user) -> MaterialRequest:
    """Send an MR back ONE rung for correction: to the approver who signed just below,
    or to whoever raised it at the first rung. The reason is compulsory."""
    reason = (comments or "").strip()
    if not reason:
        raise ValidationError("A reason is required to send this material request back")
    mr = await get_mr(db, mr_id)
    if mr.status != MRStatus.PENDING_APPROVAL.value:
        raise ValidationError(
            f"Material request is not awaiting approval (status {mr.status})")
    await engine.return_for_correction(
        db, DocType.MR.value, mr.id, user, reason, context=_mr_workflow_context(mr))
    correction = await engine.get_correction_state(db, DocType.MR.value, mr.id) or {}
    before = mr.status
    mr.status = MRStatus.RETURNED_FOR_CORRECTION.value
    mr.current_approver_name = correction.get("correction_owner_name")
    await write_audit(
        db, entity="inv_material_requests", entity_id=mr.id, entity_no=mr.mr_no,
        action=AuditAction.UPDATE, actor=user,
        before={"status": before}, after={"status": mr.status},
        summary=f"Sent material request back to "
                f"{mr.current_approver_name or 'previous approver'}: {reason}",
    )
    owner_id = correction.get("correction_owner_employee_id")
    if owner_id:
        await notifications.notify(
            db, [int(owner_id)], title=f"{mr.mr_no} sent back to you",
            body=f"{user.full_name}: {reason}",
            entity_type="MR", entity_id=mr.id,
            deep_link=f"/inventory/material-requests/{mr.id}")
    await db.commit()
    return await get_mr(db, mr.id)


async def resubmit_mr_correction(db: AsyncSession, mr_id: int, user,
                                 comments: str = "") -> MaterialRequest:
    """Hand a sent-back MR up again; it reopens at the rung that sent it back."""
    mr = await get_mr(db, mr_id)
    if mr.status != MRStatus.RETURNED_FOR_CORRECTION.value:
        raise ValidationError(
            f"Material request is not sent back for correction (status {mr.status})")
    await engine.resubmit_correction(
        db, DocType.MR.value, mr.id, user, context=_mr_workflow_context(mr))
    before = mr.status
    mr.status = MRStatus.PENDING_APPROVAL.value
    await _refresh_mr_approver(db, mr)
    await write_audit(
        db, entity="inv_material_requests", entity_id=mr.id, entity_no=mr.mr_no,
        action=AuditAction.UPDATE, actor=user,
        before={"status": before}, after={"status": mr.status},
        summary="Resubmitted material request after correction"
                + (f": {comments.strip()}" if (comments or "").strip() else ""),
    )
    await db.commit()
    return await get_mr(db, mr.id)


async def _position_name(db: AsyncSession, user) -> str | None:
    """The post the change was made in — snapshotted onto the change record."""
    position_id = getattr(user, "active_position_id", None)
    if not position_id:
        return None
    position = await db.get(HcmPosition, position_id)
    return getattr(position, "name", None)


def _mr_change(mr, row, before, after, *, stage: str, comments: str | None, user,
               position: str | None) -> MRQtyChange:
    return MRQtyChange(
        mr_id=mr.id, mr_item_id=row.id, item_id=row.item_id, item_code=row.item_code,
        item_name=row.item_name, uom_code=row.uom_code,
        from_qty=_d(before), to_qty=_d(after),
        ceiling_qty=ceiling.ceiling_of(row.requested_quantity, before),
        stage=stage, comments=(comments or "").strip()[:500] or None,
        changed_by_id=getattr(user, "id", None),
        changed_by_name=getattr(user, "full_name", None),
        changed_by_position=position,
    )


async def mr_quantity_changes(db: AsyncSession, mr_id: int, user) -> list[dict]:
    """Every quantity change made on a material request after it was raised, oldest
    first — the approval trail's numbers, which the workflow history does not hold."""
    await get_mr(db, mr_id, user=user)   # its visibility rule, not a second one
    rows = (await db.execute(
        select(MRQtyChange).where(MRQtyChange.mr_id == mr_id).order_by(MRQtyChange.id)
    )).scalars().all()
    return [{
        "id": r.id, "item_id": r.item_id, "item_code": r.item_code, "item_name": r.item_name,
        "uom_code": r.uom_code, "from_qty": float(r.from_qty), "to_qty": float(r.to_qty),
        "ceiling_qty": None if r.ceiling_qty is None else float(r.ceiling_qty),
        "stage": r.stage, "comments": r.comments, "changed_by_name": r.changed_by_name,
        "changed_by_position": r.changed_by_position, "changed_at": r.changed_at,
    } for r in rows]


async def revise_mr_items(db: AsyncSession, mr_id: int, lines: list[dict], user,
                          comments: str = "") -> MaterialRequest:
    """Change how much an MR asks for, before it is signed.

    The shortfall that raised this document is what stock could not cover on the day —
    it is a starting figure, not a purchase decision. Procurement routinely buys a
    round case rather than the exact 7 that were short, or trims a line it knows is
    already on its way. Without this the only way to change the number was to reject
    the whole request and re-run the allocation.

    PENDING_APPROVAL only, for the same reason the allocation revise is: an approved MR
    is what procurement raises a PO against, and moving the quantity underneath a PO
    would leave the two disagreeing about what was bought. A rejected one is history.
    """
    mr = await get_mr(db, mr_id, user=user)
    if mr.status != MRStatus.PENDING_APPROVAL.value:
        raise ValidationError(
            f"Material request is not awaiting approval (status {mr.status})")
    if not lines:
        raise ValidationError("Nothing to change")

    rows = {row.id: row for row in (await db.execute(
        select(MaterialRequestItem).where(MaterialRequestItem.mr_id == mr.id)
    )).scalars().all()}

    changed: list[dict] = []
    for line in lines:
        row = rows.get(line["id"])
        if row is None:
            raise ValidationError(f"Line {line['id']} is not on {mr.mr_no}")
        quantity = _d(line["quantity"])
        if quantity <= Decimal("0"):
            raise ValidationError(
                f"{row.item_code or 'Line'}: quantity must be more than zero. "
                f"Reject the request instead of asking for nothing.")
        # Already-ordered units are a fact, not a proposal. Cutting the line below them
        # would ask procurement to un-buy something.
        if quantity < _d(row.ordered_quantity):
            raise ValidationError(
                f"{row.item_code or 'Line'}: {row.ordered_quantity} already ordered, "
                f"so it cannot be cut to {quantity}.")
        # Down or left, never up (2026-11-03): more than was asked for is new demand,
        # which is a new request with its own approval — not a number changed here.
        ceiling.assert_not_raised(
            quantity, ceiling.ceiling_of(row.requested_quantity, row.quantity),
            label=row.item_code or row.item_name or "Line", uom=row.uom_code)
        if quantity == _d(row.quantity):
            continue
        changed.append({"line_id": row.id, "item_code": row.item_code,
                        "from": float(_d(row.quantity)), "to": float(quantity)})
        if row.requested_quantity is None:
            row.requested_quantity = _d(row.quantity)
        db.add(_mr_change(mr, row, row.quantity, quantity, stage="APPROVAL",
                          comments=comments, user=user,
                          position=await _position_name(db, user)))
        row.quantity = quantity

    if not changed:
        return mr

    await write_audit(
        db, entity="inv_material_requests", entity_id=mr.id, entity_no=mr.mr_no,
        action=AuditAction.UPDATE, actor=user,
        after={"revisions": changed, "comments": comments},
        summary=f"Quantities revised on {mr.mr_no} by "
                f"{getattr(user, 'full_name', '')}".strip(),
    )
    logger.info("MR %s revised by %s: %s", mr.mr_no, getattr(user, "id", None), changed)
    await db.commit()
    await db.refresh(mr)
    return mr


async def mr_item_claims(db: AsyncSession, mr_id: int, item_id: int) -> dict:
    """Who ELSE is asking for this item, itemised — the MR answer to the question the
    allocation screen answers with `allocations.competing_claims`.

    The allocation version counts claims against the SHELF, because that is what an
    allocator is spending. An MR spends nothing on the shelf; it creates purchase
    demand. So the competing documents here are the other open material requests, and
    the number that matters is how much more of this item the company is already about
    to buy — which is exactly what stops the same shortage being ordered twice.

    Not REJECTED and not this request. `ordered_quantity` rides along so a line already
    covered by a PO reads differently from one still waiting for a buyer.
    """
    from app.modules.indents.models import Indent

    rows = (await db.execute(
        select(
            MaterialRequest.id, MaterialRequest.mr_no, MaterialRequest.status,
            MaterialRequest.indent_id, MaterialRequest.indent_no,
            MaterialRequest.requested_by_name, MaterialRequest.department_name,
            MaterialRequest.project_name, MaterialRequest.priority,
            MaterialRequest.created_at,
            MaterialRequestItem.quantity, MaterialRequestItem.ordered_quantity,
        )
        .join(MaterialRequest, MaterialRequest.id == MaterialRequestItem.mr_id)
        .where(MaterialRequestItem.item_id == item_id,
               MaterialRequest.id != mr_id,
               MaterialRequest.status != MRStatus.REJECTED.value)
        .order_by(MaterialRequest.created_at.desc(), MaterialRequest.id.desc())
    )).all()

    claims = [{
        "mr_id": row.id, "mr_no": row.mr_no, "status": row.status,
        "indent_id": row.indent_id, "indent_no": row.indent_no,
        "requested_by_name": row.requested_by_name,
        "department_name": row.department_name,
        "project_name": row.project_name,
        "priority": row.priority,
        "quantity": float(_d(row.quantity)),
        "ordered_quantity": float(_d(row.ordered_quantity)),
        "created_at": row.created_at,
    } for row in rows]

    item = await db.get(Item, item_id)
    total_qty, available_qty, reserved_qty = (await db.execute(
        select(func.coalesce(func.sum(Stock.total_qty), 0),
               func.coalesce(func.sum(Stock.available_qty), 0),
               func.coalesce(func.sum(Stock.reserved_qty), 0))
        .where(Stock.item_id == item_id)
    )).one()

    return {
        "item_id": item_id,
        "item_code": item.code if item else None,
        "item_name": item.name if item else None,
        "uom_code": item.uom_code if item else None,
        "total_qty": float(_d(total_qty)),
        "available_qty": float(_d(available_qty)),
        "reserved_qty": float(_d(reserved_qty)),
        "claimed_total": float(sum((_d(row.quantity) for row in rows), Decimal("0"))),
        # Requests raised outside an indent (a manual top-up) have no indent to count,
        # so this is the number of DISTINCT indents behind the claims, not of claims.
        "indent_count": len({row.indent_id for row in rows if row.indent_id}),
        "claims": claims,
    }


# ---------------- releasing what an indent holds ----------------
#
# There is deliberately no allocate_for_indent() here any more. Deciding how much
# stock an indent gets is a human judgement, not a function -- see allocations.py
# and docs/superpowers/specs/2026-07-26-allocation-is-a-decision-CHANGE.md.

async def release_for_indent(db: AsyncSession, indent_id: int) -> Decimal:
    """Hand back everything an indent was holding — it was rejected or cancelled."""
    return await allocation.release(db, RefType.RESERVATION.value, indent_id)


# ---------------- Stock Adjustments ----------------
#
# An adjustment is the one way stock changes without a document behind it, so the
# approval rules here are the only control on it.
#
# A stock audit only ever TAKES stock off (2026-10-31). Stock that is on the shelf but
# not in the system comes in on a goods receipt, with a document behind every unit;
# an audit that could add stock was a way to mint inventory nobody bought. So every
# line is an OUT, a count above the system figure is refused, and nothing is written
# off unattended: an audit with a shortfall always waits for its approver (or its
# configured STOCK_ADJUSTMENT chain). The inward auto-approve that lived here is gone.
#
# EXCESS and OPENING_BALANCE stay in AdjustmentReason so audits raised before this
# still read; they are simply not offered, and not accepted, on a new one.
AUDIT_REASONS = (
    AdjustmentReason.CYCLE_COUNT, AdjustmentReason.DAMAGE, AdjustmentReason.EXPIRY,
    AdjustmentReason.SHORTAGE, AdjustmentReason.QUALITY_REJECTION, AdjustmentReason.OTHER,
)


async def _free_reserved_for_write_off(db: AsyncSession, adjustment, adj_item,
                                       user, combo: dict | None = None) -> None:
    """Make a write-off line postable when the stock it names is fully reserved.

    An OUT adjustment names its (bin, batch); the damaged quantity may sit entire
    inside an indent's set-aside, whose holds keep `available_qty` at zero and send
    move_stock_out() away with "Insufficient stock: 0 available". The hold is a
    QUANTITY, not a promise of that particular shelf, so the damaged share is
    cancelled off the row and floated onto the point's earliest-expiring unexpired
    free stock — the auditor's verdict is about THESE units, and the documents
    holding the rest are made whole elsewhere (`allocation.float_out_of_damage`).
    No-op while the row has enough free stock for the movement on its own.
    """
    from app.modules.inventory import allocation

    stmt = (
        select(Stock)
        .where(
            Stock.warehouse_id == adjustment.warehouse_id,
            Stock.item_id == adj_item.item_id,
            Stock.batch_id == (adj_item.batch_id or NO_BATCH),
            Stock.bin_id == (adj_item.bin_id or NO_BIN),
        )
        .with_for_update()
        .order_by(Stock.id)
    )
    # Only the combination the line writes off (2026-10-31): another brand's
    # reservations on the same shelf are not this damage's to move.
    if combo and combo.get("brand_id") is not None:
        stmt = stmt.where(Stock.brand_id == combo["brand_id"],
                          Stock.variant_id == combo["variant_id"],
                          Stock.model_id == combo["model_id"])
    for stock in (await db.execute(stmt)).scalars().all():
        shortfall = _d(adj_item.quantity) - (stock.available_qty or 0)
        if shortfall > 0:
            await allocation.float_out_of_damage(db, stock, shortfall, user)


async def _write_off_combo(db: AsyncSession, adjustment, adj_item) -> dict:
    """Which brand / variant / model a write-off line draws from (2026-10-31).

    A line that counted one combination writes off THAT combination's balance and
    no other: Brand A's shortfall never comes out of Brand B's stock. A line that
    named none (`combination_any`) draws from whichever stands there. A line written
    before audits were per brand stored no brand at all (0/0/0, not "any"); it draws
    from the unbranded balance when that covers it, else from any — its old meaning.
    """
    if adj_item.combination_any:
        return {"brand_id": None, "variant_id": None, "model_id": None}
    combo = (int(adj_item.brand_id or 0), int(adj_item.variant_id or 0),
             int(adj_item.model_id or 0))
    if combo == (0, 0, 0):
        here = await _system_qty(db, adjustment.warehouse_id, adj_item.item_id,
                                 adj_item.bin_id or 0, adj_item.batch_id or 0, combo)
        if here < _d(adj_item.quantity):
            return {"brand_id": None, "variant_id": None, "model_id": None}
    return {"brand_id": combo[0], "variant_id": combo[1], "model_id": combo[2]}


async def _post_adjustment_lines(db: AsyncSession, adjustment, adj_items, user) -> None:
    """Post an approved adjustment's lines to stock. Used by both the auto-approve
    path and the explicit approve, so the two cannot drift.

    An outward line goes through move_stock_out(), not move_stock(): the adjustment
    screen has no bin picker, so `bin_id` arrives as NO_BIN. move_stock() reads that
    literally as "the bulk bin", finds nothing there once the goods have been put away,
    and reports "Insufficient stock" against a warehouse that plainly has the item.
    move_stock_out() treats an unspecified bin as "pick from available", which is what
    a storekeeper writing off damage actually means.

    A counted line that matched (quantity 0) is the audit's evidence, not a movement,
    and is skipped.
    """
    for adj_item in adj_items:
        if _d(adj_item.quantity) <= 0:
            continue
        common = dict(
            ref_type=RefType.ADJUSTMENT.value, ref_id=adjustment.id,
            ref_no=adjustment.adjustment_no, user=user,
            warehouse_id=adjustment.warehouse_id, project_id=adj_item.project_id,
        )
        if adj_item.direction == StockDirection.OUT.value:
            combo = await _write_off_combo(db, adjustment, adj_item)
            await _free_reserved_for_write_off(db, adjustment, adj_item, user, combo)
            await move_stock_out(
                db, item_id=adj_item.item_id, qty=adj_item.quantity,
                bin_id=adj_item.bin_id or None, batch_id=adj_item.batch_id or None,
                **combo, **common,
            )
            await hooks.fire_adjustment_out(db, adjustment, adj_item, user)
        else:
            await move_stock(
                db, item_id=adj_item.item_id, qty=adj_item.quantity,
                direction=StockDirection.IN.value,
                bin_id=adj_item.bin_id, batch_id=adj_item.batch_id,
                rate=adj_item.unit_cost,
                brand_id=adj_item.brand_id or 0, variant_id=adj_item.variant_id or 0,
                model_id=adj_item.model_id or 0, **common,
            )


async def _assert_warehouse_visible(db: AsyncSession, warehouse_id: int, user) -> Warehouse:
    warehouse = await db.get(Warehouse, warehouse_id)
    if not warehouse:
        raise NotFoundError(f"Warehouse {warehouse_id} not found")
    visible = await _warehouse_ids_for_user(db, user)
    if visible is not None and warehouse_id not in visible:
        raise PermissionError_(f"{warehouse.name} is outside the stock you can see")
    return warehouse


async def _system_qty(db: AsyncSession, warehouse_id: int, item_id: int,
                      bin_id: int = 0, batch_id: int = 0,
                      combo: tuple[int, int, int] | None = None) -> Decimal:
    """What the system holds, read at save time - never taken from the client.
    `combo` narrows to one brand / variant / model exactly; None sums them all."""
    stmt = select(func.coalesce(func.sum(Stock.total_qty), 0)).where(
        Stock.warehouse_id == warehouse_id, Stock.item_id == item_id)
    if bin_id:
        stmt = stmt.where(Stock.bin_id == bin_id)
    if batch_id:
        stmt = stmt.where(Stock.batch_id == batch_id)
    if combo is not None:
        stmt = stmt.where(Stock.brand_id == combo[0], Stock.variant_id == combo[1],
                          Stock.model_id == combo[2])
    return _d((await db.execute(stmt)).scalar_one())


def _line_combo(line) -> tuple[int, int, int] | None:
    """The exact brand / variant / model a request line counts, or None for "every
    combination at the lot together" (a line that names none — the old shape)."""
    if line.brand_id is None and line.variant_id is None and line.model_id is None:
        return None
    return (int(line.brand_id or 0), int(line.variant_id or 0), int(line.model_id or 0))


async def adjustment_count_sheet(db: AsyncSession, warehouse_id: int, user) -> list[dict]:
    """Every item the system holds at a warehouse, summed over bins, batches and
    projects - the left-hand column of a stock audit."""
    await _assert_warehouse_visible(db, warehouse_id, user)
    rows = (await db.execute(
        select(
            Stock.item_id,
            func.max(Stock.item_code), func.max(Stock.item_name), func.max(Stock.uom_code),
            func.sum(Stock.total_qty), func.sum(Stock.reserved_qty),
        )
        .where(Stock.warehouse_id == warehouse_id)
        .group_by(Stock.item_id)
        .having(func.sum(Stock.total_qty) != 0)
        .order_by(func.max(Stock.item_code))
    )).all()
    return [
        {"item_id": r[0], "item_code": r[1], "item_name": r[2], "uom_code": r[3],
         "system_qty": float(_d(r[4])), "reserved_qty": float(_d(r[5]))}
        for r in rows
    ]


async def _adjustment_ladder(db: AsyncSession, user):
    """The configured Stock Audit chain for this raiser's project, or None."""
    from app.platform.workflow import ladder as wf_ladder

    position_id = getattr(user, "active_position_id", None)
    project_id, _name = await wf_ladder.project_for(db, position_id, user)
    raiser_role_id = await wf_ladder.role_of_position(db, position_id)
    return await wf_ladder.find_ladder(
        db, project_id, DocType.STOCK_ADJUSTMENT.value, raiser_role_id)


def _mark_adjustment_approved(adjustment: StockAdjustment, user) -> None:
    adjustment.status = AdjustmentStatus.APPROVED.value
    adjustment.approved_by_id = getattr(user, "id", None)
    adjustment.approved_by_name = getattr(user, "full_name", None)
    adjustment.approved_at = utcnow()
    adjustment.current_approver_name = None


async def create_stock_adjustment(db: AsyncSession, data, user) -> StockAdjustment:
    """Raise a stock audit / adjustment.

    Approval, in order:
      * nothing differs (every counted line matched) - recorded as APPROVED at once,
        there is nothing to post and nothing to sign;
      * the raiser's project configured a STOCK_ADJUSTMENT chain on Approval Flow -
        the engine decides (rule 8), and NO_APPROVAL there posts immediately;
      * otherwise the old rule: small inward corrections post, anything outward or
        larger waits for one holder of `stock.adjust.approve` who is not the raiser.
    """
    warehouse = await _assert_warehouse_visible(db, data.warehouse_id, user)
    if not data.items:
        raise ValidationError("A stock audit needs at least one line")
    # Rule 3: the reason is an enum, not free text. A stock audit only ever TAKES stock
    # off (2026-10-31): EXCESS and OPENING_BALANCE stay in the enum so audits raised
    # before this still read, but no new audit may name them.
    valid_reasons = [r.value for r in AUDIT_REASONS]
    if data.reason not in valid_reasons:
        raise ValidationError(
            f"{data.reason!r} is not a stock audit reason. A stock audit only writes "
            f"stock off; use one of: {', '.join(valid_reasons)}. Stock that arrives "
            "comes in on a goods receipt.")

    # Validated before anything is written. An adjustment naming an item that is not
    # in the master used to be accepted, snapshot its code as NULL, and then fail on
    # the FK the moment it posted - after the document already had a number.
    items_by_id: dict[int, Item] = {}
    seen: set[tuple] = set()
    for line in data.items:
        if line.physical_qty is None:
            if line.direction != StockDirection.OUT.value:
                raise ValidationError(
                    "A stock audit only writes stock off. Each line needs a physical "
                    "count, or a write-off quantity (direction OUT).")
            if line.quantity is None or _d(line.quantity) <= 0:
                raise ValidationError("Adjustment quantity must be positive")
        # Per brand / variant / model (2026-10-31): two brands on one shelf are two
        # balances and two lines; the same one twice is the same stock counted twice.
        key = (line.item_id, line.bin_id or 0, line.batch_id or 0, _line_combo(line))
        if key in seen:
            raise ValidationError(
                "The same item, batch, location and brand is on this audit twice. "
                "Count it once.")
        seen.add(key)
        if line.item_id not in items_by_id:
            item = await db.get(Item, line.item_id)
            if item is None:
                raise NotFoundError(f"Item {line.item_id} not found in the item master")
            items_by_id[line.item_id] = item

    # What each line takes off, worked out against TODAY's shelf before a number is
    # minted. A count above the system figure is refused outright: an audit never adds
    # stock (2026-10-31), whatever the reason says.
    plans: list[tuple] = []
    # Codes are not tagged by brand: one batch and location holds ONE pool of units and
    # packs whichever brand rows stand on it. Two lines of that lot (two brands) may not
    # write the same code off twice.
    codes_by_lot: dict[tuple, set[str]] = {}
    for item_data in data.items:
        lot = (item_data.item_id, item_data.batch_id or 0, item_data.bin_id or 0)
        mine = {str(c).strip() for c in (item_data.serial_numbers or []) if str(c).strip()}
        twice = codes_by_lot.setdefault(lot, set()) & mine
        if twice:
            raise ValidationError(
                f"{', '.join(sorted(twice)[:3])} is picked on two lines of this audit. "
                "A code is written off once.")
        codes_by_lot[lot] |= mine
    for item_data in data.items:
        item = items_by_id[item_data.item_id]
        combo = _line_combo(item_data)
        system_qty = await _system_qty(
            db, data.warehouse_id, item_data.item_id,
            item_data.bin_id or 0, item_data.batch_id or 0, combo)
        if item_data.physical_qty is not None:
            physical_qty = _d(item_data.physical_qty)
            if physical_qty > system_qty:
                raise ValidationError(
                    f"{item.code} — counted {physical_qty:g}, but the system holds "
                    f"{system_qty:g} here. A stock audit only records a shortfall; stock "
                    "that is on the shelf but not in the system comes in on a goods "
                    "receipt.")
            qty = system_qty - physical_qty
        else:
            physical_qty = None
            qty = _d(item_data.quantity)
            if qty > system_qty:
                raise ValidationError(
                    f"{item.code} — writing off {qty:g}, but only {system_qty:g} is here.")
        if qty > 0:
            await hooks.fire_adjustment_validate(db, data.warehouse_id, item_data, qty)
        plans.append((item_data, item, system_qty, physical_qty, qty))

    # Whose paper it is on (2026-11-11): selected, opening on the default organisation.
    from app.platform.doc_numbering import scope as org_scope
    scope = await org_scope.resolve_free(db, data)
    adj_no = await next_number(db, "adj", **(org_scope.args_of(scope) if scope else {}))
    adjustment = StockAdjustment(
        adjustment_no=adj_no,
        warehouse_id=data.warehouse_id,
        warehouse_name=warehouse.name,
        reason=data.reason,
        status=AdjustmentStatus.PENDING_APPROVAL.value,
        remarks=data.remarks,
        created_by_id=getattr(user, "id", None),
        created_by_name=getattr(user, "full_name", None),
    )
    if scope:
        org_scope.stamp_with_project(adjustment, scope)
    db.add(adjustment)
    await db.flush()

    total_qty = Decimal("0")
    # Collected as we go: adjustment.items is a lazy relationship, and touching it
    # before the row is reloaded raises MissingGreenlet under async.
    adj_items: list[StockAdjustmentItem] = []
    for item_data, item, system_qty, physical_qty, qty in plans:
        cost = _d(item_data.unit_cost or 0)
        combo = _line_combo(item_data)
        # Every line is a write-off (2026-10-31); a matched count is evidence, not a
        # movement, and posts nothing.
        direction = StockDirection.OUT.value
        total_qty += qty

        adj_items.append(StockAdjustmentItem(
            adjustment_id=adjustment.id,
            item_id=item_data.item_id,
            item_code=item.code,
            item_name=item.name,
            uom_code=item.uom_code,
            bin_id=item_data.bin_id or NO_BIN,
            batch_id=item_data.batch_id or NO_BATCH,
            project_id=item_data.project_id or NO_PROJECT,
            direction=direction,
            quantity=qty,
            system_qty=system_qty,
            physical_qty=physical_qty,
            unit_cost=cost,
            serial_numbers=item_data.serial_numbers or None,
            remarks=item_data.remarks,
            # The exact combination this line counted; `combination_any` marks a line
            # that named none, so posting draws from whichever brand stands there.
            brand_id=combo[0] if combo else 0,
            variant_id=combo[1] if combo else 0,
            model_id=combo[2] if combo else 0,
            combination_any=combo is None,
        ))
    await combinations.fill_names(db, adj_items)
    db.add_all(adj_items)
    await db.flush()

    outcome = "for approval"
    if total_qty == 0:
        _mark_adjustment_approved(adjustment, user)
        outcome = "with no difference to post"
    elif await _adjustment_ladder(db, user) is not None:
        instance = await engine.start(
            db, DocType.STOCK_ADJUSTMENT.value, adjustment.id,
            {
                "doc_no": adjustment.adjustment_no,
                "doc_summary": f"Stock audit {adjustment.adjustment_no} at {warehouse.name}",
                "requester_position_id": getattr(user, "active_position_id", None),
                "warehouse_id": adjustment.warehouse_id,
                "total_quantity": float(total_qty),
            },
            user,
        )
        if instance.status == InstanceStatus.APPROVED.value:
            _mark_adjustment_approved(adjustment, user)
            await db.flush()
            await _post_adjustment_lines(db, adjustment, adj_items, user)
            outcome = "and approved by its chain"
        else:
            adjustment.current_approver_name = await engine.current_approver_label(
                db, DocType.STOCK_ADJUSTMENT.value, adjustment.id)
    # Otherwise it waits for a holder of `stock.adjust.approve`. Stock is never written
    # off unattended, however small; the inward auto-approve that used to sit here went
    # with inward audits themselves (2026-10-31).

    await write_audit(
        db, entity="inv_adjustments", entity_id=adjustment.id,
        entity_no=adjustment.adjustment_no, action=AuditAction.CREATE, actor=user,
        after={"status": adjustment.status, "reason": adjustment.reason,
               "warehouse_id": adjustment.warehouse_id,
               "total_qty": str(total_qty), "lines": len(adj_items)},
        summary=f"Stock audit {adjustment.adjustment_no} raised {outcome}",
    )
    await db.commit()
    # Name the relationship: a bare refresh expires it, so the first caller to read
    # .items (the response model, for one) would lazy-load outside the greenlet.
    await db.refresh(adjustment, ["items"])
    return adjustment


async def _adjustment_can_act(db: AsyncSession, adjustment: StockAdjustment, user) -> bool:
    """May this login approve or reject the audit right now."""
    if user is None or adjustment.status != AdjustmentStatus.PENDING_APPROVAL.value:
        return False
    instance = await engine_instance_for(db, DocType.STOCK_ADJUSTMENT.value, adjustment.id)
    if instance is not None and instance.status == InstanceStatus.IN_PROGRESS.value:
        return await engine.can_act_now(
            db, DocType.STOCK_ADJUSTMENT.value, adjustment.id, user)
    from app.platform.workflow.engine import is_workflow_admin
    if await is_workflow_admin(db, user):
        return True
    if getattr(user, "id", None) == adjustment.created_by_id:
        return False
    granted = await get_user_permissions(db, user, getattr(user, "active_position_id", None))
    return perms.STOCK_ADJUST_APPROVE in granted


async def act_on_adjustment(db: AsyncSession, adjustment_id: int, action: str, user,
                            remarks: str | None = None) -> StockAdjustment:
    action = (action or "").upper()
    if action not in ("APPROVE", "REJECT"):
        raise ValidationError(f"Invalid action {action}")

    adjustment = (await db.execute(
        select(StockAdjustment)
        # .items is a lazy relationship: reading it after a plain select raises
        # MissingGreenlet under async, so approving an adjustment 500'd before it
        # posted a single movement. Load it with the parent instead.
        .options(selectinload(StockAdjustment.items))
        .where(StockAdjustment.id == adjustment_id)
    )).scalar_one_or_none()
    if not adjustment:
        raise NotFoundError(f"Stock adjustment {adjustment_id} not found")
    if adjustment.status != AdjustmentStatus.PENDING_APPROVAL.value:
        raise ValidationError(f"Adjustment is in status {adjustment.status}, cannot change")
    # An audit raised before inward audits were retired (2026-10-31) may still carry a
    # line that ADDS stock. It can be rejected, never approved: approving it would mint
    # inventory with no receipt behind it.
    if action == "APPROVE" and any(
            item.direction == StockDirection.IN.value and _d(item.quantity) > 0
            for item in adjustment.items):
        raise ValidationError(
            f"{adjustment.adjustment_no} adds stock, which a stock audit can no longer "
            "do. Reject it — stock on the shelf but not in the system comes in on a "
            "goods receipt.")

    before = {"status": adjustment.status}
    actor_id = getattr(user, "id", None)
    instance = await engine_instance_for(db, DocType.STOCK_ADJUSTMENT.value, adjustment.id)
    if instance is not None and instance.status == InstanceStatus.IN_PROGRESS.value:
        # A configured chain: the engine decides whether this caller is on the current
        # rung, whether rungs remain, and what the self-approval policy allows.
        instance = await engine.act(
            db, DocType.STOCK_ADJUSTMENT.value, adjustment.id,
            ApprovalAction.APPROVED.value if action == "APPROVE"
            else ApprovalAction.REJECTED.value,
            user, remarks or "",
            {"doc_no": adjustment.adjustment_no},
        )
        if instance.status == InstanceStatus.APPROVED.value:
            _mark_adjustment_approved(adjustment, user)
            await _post_adjustment_lines(db, adjustment, adjustment.items, user)
        elif instance.status == InstanceStatus.REJECTED.value:
            adjustment.status = AdjustmentStatus.REJECTED.value
            adjustment.current_approver_name = None
        else:
            adjustment.current_approver_name = await engine.current_approver_label(
                db, DocType.STOCK_ADJUSTMENT.value, adjustment.id)
    else:
        if actor_id is not None and actor_id == adjustment.created_by_id:
            raise PermissionError_(
                "You raised this stock audit, so you cannot approve or reject it. "
                "Ask another storekeeper or the warehouse in-charge to action it."
            )
        from app.platform.workflow.engine import is_workflow_admin
        is_admin = await is_workflow_admin(db, user)
        if action == "APPROVE":
            _mark_adjustment_approved(adjustment, user)
            await _post_adjustment_lines(db, adjustment, adjustment.items, user)
        else:
            adjustment.status = AdjustmentStatus.REJECTED.value

    # No column exists for a rejection reason, so it is appended to the remarks the
    # document already carries. Without it a rejection is unexplainable after the fact.
    if adjustment.status == AdjustmentStatus.REJECTED.value and remarks:
        who = getattr(user, "full_name", None) or "approver"
        note = f"[Rejected by {who}] {remarks}"
        adjustment.remarks = f"{adjustment.remarks}\n{note}" if adjustment.remarks else note

    await write_audit(
        db, entity="inv_adjustments", entity_id=adjustment.id,
        entity_no=adjustment.adjustment_no, action=AuditAction.UPDATE, actor=user,
        before=before, after={"status": adjustment.status},
        summary=f"Stock audit {adjustment.adjustment_no} {adjustment.status.lower()}",
    )
    await db.commit()
    await db.refresh(adjustment, ["items"])
    return adjustment


async def list_adjustments(db: AsyncSession, params: PageParams, warehouse_id: int | None = None,
                           status: str | None = None, user=None, *,
                           search: str | None = None, reason: str | None = None,
                           date_from: date | None = None,
                           date_to: date | None = None) -> dict:
    stmt = select(StockAdjustment)
    if search and search.strip():
        # Audit number, who raised it, or any item counted on it — "which audits
        # touched this item" is the question an auditor actually asks.
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(
            StockAdjustment.adjustment_no.like(like),
            StockAdjustment.created_by_name.like(like),
            StockAdjustment.id.in_(
                select(StockAdjustmentItem.adjustment_id).where(or_(
                    StockAdjustmentItem.item_code.like(like),
                    StockAdjustmentItem.item_name.like(like),
                ))
            ),
        ))
    if reason:
        stmt = stmt.where(StockAdjustment.reason == reason)
    if date_from:
        stmt = stmt.where(StockAdjustment.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        stmt = stmt.where(StockAdjustment.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if user is not None:
        stmt = stmt.where(await scope_condition(
            db, user,
            owner_col=StockAdjustment.created_by_id,
            warehouse_col=StockAdjustment.warehouse_id,
            warehouse_ids=await _warehouse_ids_for_user(db, user),
        ))
    if warehouse_id:
        stmt = stmt.where(StockAdjustment.warehouse_id == warehouse_id)
    if status:
        stmt = stmt.where(StockAdjustment.status == status)
    return await paginate(db, stmt.order_by(StockAdjustment.id.desc()), params)


async def get_adjustment(db: AsyncSession, adjustment_id: int, user=None) -> StockAdjustment:
    adj = (await db.execute(
        select(StockAdjustment).where(
            StockAdjustment.id == adjustment_id,
            # Same scope the list applies. A document hidden from the list must not
            # be readable by putting its id in the URL.
            await scope_condition(
                db, user,
                owner_col=StockAdjustment.created_by_id,
                warehouse_col=StockAdjustment.warehouse_id,
                warehouse_ids=await _warehouse_ids_for_user(db, user),
            ) if user is not None else true(),
        )
    )).scalar_one_or_none()
    if not adj and user is not None:
        # An approver on a configured chain may sit outside the warehouse's scope;
        # the document they were asked to sign must still open for them.
        candidate = await db.get(StockAdjustment, adjustment_id)
        if candidate is not None and await engine.can_act_now(
                db, DocType.STOCK_ADJUSTMENT.value, adjustment_id, user):
            adj = candidate
    if not adj:
        raise NotFoundError(f"Stock adjustment {adjustment_id} not found")
    adj.can_act = await _adjustment_can_act(db, adj, user)
    return adj


# ---------------- Stock Replenishment ----------------

async def get_stock_detail(db: AsyncSession, stock_id: int, user=None) -> dict:
    """One balance row opened up: every lot of that item in that warehouse, and the
    full walk down the location tree to each one.

    A stk_balance row is already one lot (item + bin + batch + project), so the answer
    to "where is this and what else of it is here" is its siblings in the same
    warehouse. Batch mfg/vendor detail lives in stk_batches, which the warehouse module
    owns and inventory may not import (rule 5) — batch number and expiry are on the
    balance row itself and are what the shelf needs.
    """
    stock = await db.get(Stock, stock_id)
    if stock is None:
        raise NotFoundError(f"Stock row {stock_id} not found")
    warehouse_ids = await _scoped_warehouse_ids(db, user)
    if warehouse_ids is not None and stock.warehouse_id not in warehouse_ids:
        raise PermissionError_("Warehouse is outside your assigned office")

    warehouse = await db.get(Warehouse, stock.warehouse_id)
    locations = {
        loc.id: loc for loc in (await db.execute(
            select(WarehouseLocation)
            .where(WarehouseLocation.warehouse_id == stock.warehouse_id)
        )).scalars().all()
    }

    def path_to(bin_id: int) -> list[str]:
        """Warehouse -> ... -> bin. Ancestry is walked from parent_id, never stored."""
        trail, current, guard = [], locations.get(bin_id), 0
        while current is not None and guard < 20:
            trail.append(current.name or current.code)
            current, guard = locations.get(current.parent_id), guard + 1
        head = warehouse.name if warehouse else str(stock.warehouse_id)
        return [head, *reversed(trail)]

    rows = (await db.execute(
        select(Stock)
        .where(Stock.item_id == stock.item_id, Stock.warehouse_id == stock.warehouse_id)
        .order_by(Stock.expiry_date.is_(None), Stock.expiry_date.asc(), Stock.bin_id)
    )).scalars().all()

    today = ist_today()
    held = await _indent_held_by_stock(db, [r.id for r in rows])
    lots = [{
        "id": r.id, "bin_id": r.bin_id, "bin_code": r.bin_code,
        "batch_id": r.batch_id, "batch_no": r.batch_no, "expiry_date": r.expiry_date,
        "days_to_expiry": (_as_date(r.expiry_date) - today).days if r.expiry_date else None,
        "available_qty": float(r.available_qty or 0),
        "reserved_qty": float(r.reserved_qty or 0),
        "indent_held_qty": float(held.get(r.id, 0)),
        "total_qty": float(r.total_qty or 0),
        "project_name": r.project_name, "serial_number": r.serial_number,
        "asset_code": r.asset_code,
        "location_path": path_to(r.bin_id),
    } for r in rows]

    return {
        "id": stock.id, "item_id": stock.item_id, "item_code": stock.item_code,
        "item_name": stock.item_name, "uom_code": stock.uom_code,
        "warehouse_id": stock.warehouse_id,
        "warehouse_name": warehouse.name if warehouse else stock.warehouse_name,
        "location_path": path_to(stock.bin_id),
        "total_available": sum(lot["available_qty"] for lot in lots),
        "total_reserved": sum(lot["reserved_qty"] for lot in lots),
        "total_on_hand": sum(lot["total_qty"] for lot in lots),
        "lots": lots,
        **await _indent_set_aside(db, stock.item_id, stock.warehouse_id),
    }


async def _indent_set_aside(db: AsyncSession, item_id: int, warehouse_id: int) -> dict:
    """Each indent's quantity hold on this item at this point, oldest first."""
    rows = (await db.execute(
        select(Reservation.ref_id, func.max(Reservation.ref_no),
               func.sum(Reservation.quantity), func.min(Reservation.created_at),
               func.min(Reservation.created_by_name))
        .where(Reservation.item_id == item_id, Reservation.warehouse_id == warehouse_id,
               Reservation.ref_type == RefType.RESERVATION.value,
               Reservation.status == ReservationStatus.ACTIVE.value)
        .group_by(Reservation.ref_id)
        .order_by(func.min(Reservation.created_at))
    )).all()
    items = [{"indent_id": ref_id, "indent_no": ref_no, "quantity": float(qty or 0),
              "since": since, "by_name": by_name}
             for ref_id, ref_no, qty, since, by_name in rows]
    return {"set_aside": items, "set_aside_total": sum(i["quantity"] for i in items)}


async def get_item_locations(
    db: AsyncSession, 
    warehouse_id: int, 
    item_id: int | None = None, 
    location_id: int | None = None, 
    user=None
) -> list[dict]:
    """Every location holding this stock in this warehouse, complete with full hierarchy and batches."""
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    if warehouse_ids is not None and warehouse_id not in warehouse_ids:
        raise PermissionError_("Warehouse is outside your assigned office")

    warehouse = await db.get(Warehouse, warehouse_id)
    if not warehouse:
        raise NotFoundError(f"Warehouse {warehouse_id} not found")

    locations = {
        loc.id: loc for loc in (await db.execute(
            select(WarehouseLocation)
            .where(WarehouseLocation.warehouse_id == warehouse_id)
        )).scalars().all()
    }
    
    def path_to(bin_id: int) -> list[str]:
        trail, current, guard = [], locations.get(bin_id), 0
        while current is not None and guard < 20:
            trail.append(current.name or current.code)
            current, guard = locations.get(current.parent_id), guard + 1
        return [warehouse.name, *reversed(trail)]

    query = select(Stock).where(Stock.warehouse_id == warehouse_id, Stock.available_qty > 0)
    if item_id is not None:
        query = query.where(Stock.item_id == item_id)
    if location_id is not None:
        query = query.where(Stock.bin_id == location_id)
        
    rows = (await db.execute(
        query.order_by(Stock.item_id, Stock.bin_id, Stock.expiry_date.is_(None), Stock.expiry_date.asc())
    )).scalars().all()

    today = ist_today()
    items_map = {}
    
    item_ids = {r.item_id for r in rows}
    items = {
        i.id: i for i in (await db.execute(
            select(Item).where(Item.id.in_(item_ids))
        )).scalars().all()
    } if item_ids else {}

    for r in rows:
        if r.item_id not in items_map:
            item = items.get(r.item_id)
            items_map[r.item_id] = {
                "item_id": r.item_id,
                "item_code": item.code if item else None,
                "item_name": item.name if item else None,
                "uom_code": getattr(item, "uom_code", None) if item else None,
                "warehouse_id": warehouse_id,
                "warehouse_name": warehouse.name,
                "total_available": Decimal("0"),
                "total_reserved": Decimal("0"),
                "total_on_hand": Decimal("0"),
                "locations": {}
            }

        i_data = items_map[r.item_id]
        i_data["total_available"] += (r.available_qty or Decimal("0"))
        i_data["total_reserved"] += (r.reserved_qty or Decimal("0"))
        i_data["total_on_hand"] += (r.total_qty or Decimal("0"))

        locs_map = i_data["locations"]
        if r.bin_id not in locs_map:
            locs_map[r.bin_id] = {
                "bin_id": r.bin_id,
                "bin_code": r.bin_code,
                "location_path": path_to(r.bin_id),
                "total_available": Decimal("0"),
                "total_reserved": Decimal("0"),
                "total_on_hand": Decimal("0"),
                "batches": [],
            }

        loc_data = locs_map[r.bin_id]
        loc_data["total_available"] += (r.available_qty or Decimal("0"))
        loc_data["total_reserved"] += (r.reserved_qty or Decimal("0"))
        loc_data["total_on_hand"] += (r.total_qty or Decimal("0"))

        loc_data["batches"].append({
            "stock_id": r.id,
            "batch_id": r.batch_id,
            "batch_no": r.batch_no,
            "expiry_date": r.expiry_date,
            "days_to_expiry": (_as_date(r.expiry_date) - today).days if r.expiry_date else None,
            "available_qty": float(r.available_qty or 0),
            "reserved_qty": float(r.reserved_qty or 0),
            "total_qty": float(r.total_qty or 0),
            "project_name": r.project_name,
            "serial_number": r.serial_number,
            "asset_code": r.asset_code,
        })

    for i_data in items_map.values():
        i_data["locations"] = list(i_data["locations"].values())
        i_data["total_available"] = float(i_data["total_available"])
        i_data["total_reserved"] = float(i_data["total_reserved"])
        i_data["total_on_hand"] = float(i_data["total_on_hand"])
        for loc in i_data["locations"]:
            loc["total_available"] = float(loc["total_available"])
            loc["total_reserved"] = float(loc["total_reserved"])
            loc["total_on_hand"] = float(loc["total_on_hand"])

    return list(items_map.values())


# ---------------- replenishment rules (per item, per warehouse) ----------------
#
# ponytail: the rules live in one sys_settings JSON row, not a new table — the brief
# forbids schema changes and this is a handful of numbers per item/warehouse. `text`
# holds ~65 KB, i.e. roughly a thousand rules; move to a stk_ table if it ever fills up.
REPLENISHMENT_RULES_KEY = "inventory.replenishment_rules"


def _rule_key(warehouse_id: int, item_id: int) -> str:
    return f"{warehouse_id}:{item_id}"


async def load_replenishment_rules(db: AsyncSession) -> dict[str, dict]:
    raw = await get_setting(db, REPLENISHMENT_RULES_KEY)
    return json.loads(raw) if raw else {}


async def list_replenishment_rules(db: AsyncSession, warehouse_id: int | None = None,
                                   item_id: int | None = None, user=None) -> list[dict]:
    """Every configured rule, with the live availability it is judged against."""
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    rules_map = await load_replenishment_rules(db)

    out = []
    for rule in rules_map.values():
        if warehouse_id and rule["warehouse_id"] != warehouse_id:
            continue
        if item_id and rule["item_id"] != item_id:
            continue
        if warehouse_ids is not None and rule["warehouse_id"] not in warehouse_ids:
            continue
        item = await db.get(Item, rule["item_id"])
        warehouse = await db.get(Warehouse, rule["warehouse_id"])
        available = await _available_at(db, rule["item_id"], rule["warehouse_id"])
        out.append({
            **rule,
            "item_code": item.code if item else None,
            "item_name": item.name if item else None,
            "uom_code": item.uom_code if item else None,
            "warehouse_name": warehouse.name if warehouse else None,
            "available_qty": available,
            "is_breached": available < rule["min_qty"],
        })
    return sorted(out, key=lambda r: (r["warehouse_name"] or "", r["item_name"] or ""))


async def save_replenishment_rule(db: AsyncSession, data, user) -> dict:
    """Create or replace the rule for one item in one warehouse."""
    if data.max_qty < data.min_qty:
        raise ValidationError("Maximum quantity cannot be below the minimum")
    if await db.get(Item, data.item_id) is None:
        raise NotFoundError(f"Item {data.item_id} not found")
    if await db.get(Warehouse, data.warehouse_id) is None:
        raise NotFoundError(f"Warehouse {data.warehouse_id} not found")

    rules_map = await load_replenishment_rules(db)
    rules_map[_rule_key(data.warehouse_id, data.item_id)] = data.model_dump()
    await set_setting(db, REPLENISHMENT_RULES_KEY, json.dumps(rules_map),
                      value_type="json", category="inventory")
    await write_audit(
        db, entity="sys_settings", entity_id=0, entity_no=REPLENISHMENT_RULES_KEY,
        action=AuditAction.UPDATE, actor=user, after=data.model_dump(),
        summary="Replenishment rule saved")
    await db.commit()
    rows = await list_replenishment_rules(db, data.warehouse_id, data.item_id, user)
    return rows[0]


async def delete_replenishment_rule(db: AsyncSession, warehouse_id: int, item_id: int,
                                    user) -> None:
    rules_map = await load_replenishment_rules(db)
    if rules_map.pop(_rule_key(warehouse_id, item_id), None) is None:
        raise NotFoundError("No replenishment rule for that item and warehouse")
    await set_setting(db, REPLENISHMENT_RULES_KEY, json.dumps(rules_map),
                      value_type="json", category="inventory")
    await write_audit(
        db, entity="sys_settings", entity_id=0, entity_no=REPLENISHMENT_RULES_KEY,
        action=AuditAction.DELETE, actor=user,
        before={"warehouse_id": warehouse_id, "item_id": item_id},
        summary="Replenishment rule removed")
    await db.commit()


async def _available_at(db: AsyncSession, item_id: int, warehouse_id: int) -> float:
    stmt = select(func.coalesce(func.sum(Stock.available_qty), 0)).where(
        Stock.item_id == item_id, Stock.warehouse_id == warehouse_id)
    return float((await db.execute(stmt)).scalar() or 0)


async def notify_if_below_minimum(db: AsyncSession, item_id: int, warehouse_id: int,
                                  before_qty: float, after_qty: float) -> None:
    """Tell the warehouse and inventory when a move takes an item under its minimum.

    Only on the crossing, so a warehouse that is already short is not re-notified on
    every issue. Never raises: a stock movement must not fail because nobody could be
    told about it.
    """
    try:
        rule = (await load_replenishment_rules(db)).get(_rule_key(warehouse_id, item_id))
        if not rule or not (before_qty >= rule["min_qty"] > after_qty):
            return

        warehouse = await db.get(Warehouse, warehouse_id)
        item = await db.get(Item, item_id)
        targets = await recipients_for(db, "STOCK_BELOW_THRESHOLD")
        if warehouse is not None and warehouse.incharge_id:
            targets = targets | {warehouse.incharge_id}
        if not targets:
            return

        await notifications.notify(
            db, targets,
            title=f"{item.code if item else item_id} below minimum",
            body=(f"{after_qty:g} left at {warehouse.name if warehouse else warehouse_id} "
                  f"(minimum {rule['min_qty']:g}, reorder {rule['reorder_qty']:g})."),
            deep_link="/inventory/replenishment",
            entity_type="stk_balance", entity_id=item_id,
        )
    except Exception:  # noqa: BLE001 — see docstring
        logger.exception("Replenishment notification failed for item %s wh %s",
                         item_id, warehouse_id)


async def get_stock_replenishment(db: AsyncSession, warehouse_id: int | None = None,
                                  category_id: int | None = None,
                                  criticality: str | None = None, user=None) -> list[dict]:
    """What needs reordering: rule breaches first, then plain reorder-level shortfalls."""
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    can_view_valuation = await _can_view_valuation(db, user)

    results = []
    ruled_items = set()

    # The breached rules first, and their items fetched in ONE round trip rather than
    # a `db.get(Item, ...)` per rule. Same rows, same order, same scope.
    rules = await list_replenishment_rules(db, warehouse_id, user=user)
    ruled_items = {rule["item_id"] for rule in rules}
    breached = [rule for rule in rules if rule["is_breached"]]
    rule_items: dict[int, Item] = {}
    if breached:
        rule_items = {
            row.id: row for row in (await db.execute(
                select(Item).where(Item.id.in_({r["item_id"] for r in breached}))
            )).scalars().all()
        }

    for rule in breached:
        item = rule_items.get(rule["item_id"])
        if category_id and (item is None or item.category_id != category_id):
            continue
        results.append({
            "item_id": rule["item_id"],
            "item_code": rule["item_code"], "item_name": rule["item_name"],
            "uom_code": rule["uom_code"],
            "category_name": str(item.category_id) if item and item.category_id else None,
            "warehouse_id": rule["warehouse_id"],
            "warehouse_name": rule["warehouse_name"],
            "available_qty": rule["available_qty"],
            "reorder_level": rule["min_qty"],
            "min_order_qty": rule["reorder_qty"],
            # Top back up to max if one is set, else order the configured reorder batch.
            "suggested_order_qty": max(
                rule["reorder_qty"], rule["max_qty"] - rule["available_qty"]),
            "lead_time_days": getattr(item, "lead_time_days", 7),
            "last_purchase_price": (
                float(getattr(item, "purchase_price", 0) or 0)
                if can_view_valuation else None
            ),
            "criticality": criticality or "HIGH",
        })

    stmt = select(Item).where(Item.is_active.is_(True), Item.reorder_level.isnot(None), Item.reorder_level > 0)
    if category_id:
        stmt = stmt.where(Item.category_id == category_id)

    items = [i for i in (await db.execute(stmt)).scalars().all()
             if i.id not in ruled_items]

    # ONE grouped query for every item's on-hand quantity (2026-09-03).
    #
    # This was a `SUM(available_qty)` per item inside a Python loop, with no pagination
    # and no limit, on the endpoint `home.summary` calls on every dashboard load —
    # which is every sign-in. Measured on a copy of the live database: 86 ms with the
    # 87 items that exist today, 4.9 seconds at 5,000 items, and a 55-second median
    # under only 200 concurrent users, dragging every other screen down with it because
    # the queries hold the pool.
    #
    # It was invisible because NOT ONE live item has a reorder level set, so the loop
    # ran zero times. What wakes it is an administrator filling that column in from the
    # item form — a data-entry action, with no deploy and no warning.
    #
    # The scope is unchanged and still applied to the aggregate: `_apply_warehouse_scope`
    # narrows to the same warehouse set `_scoped_warehouse_ids` resolved for this user,
    # so an item is still summed only over the points this login may see. An item with
    # no balance row inside that scope is absent from the result and reads as 0, which
    # is what the per-item COALESCE did.
    on_hand: dict[int, float] = {}
    if items:
        totals_stmt = (
            select(Stock.item_id, func.coalesce(func.sum(Stock.available_qty), 0))
            .where(Stock.item_id.in_([i.id for i in items]))
            .group_by(Stock.item_id)
        )
        totals_stmt = _apply_warehouse_scope(
            totals_stmt, Stock.warehouse_id, warehouse_ids,
        )
        on_hand = {row[0]: float(row[1] or 0)
                   for row in (await db.execute(totals_stmt)).all()}

    # Hoisted out of the loop: it is the same warehouse for every row, and it used to
    # be re-fetched once per item that fell short.
    wh_name = None
    if warehouse_id:
        wh = await db.get(Warehouse, warehouse_id)
        wh_name = wh.name if wh else None

    for item in items:
        avail_qty = on_hand.get(item.id, 0.0)
        reorder_lvl = float(item.reorder_level or 0)

        if avail_qty < reorder_lvl:
            min_order = float(item.min_order_qty or 1)
            reorder_qty = float(item.reorder_qty or (reorder_lvl * 2 - avail_qty))
            suggested = max(reorder_qty, min_order)

            results.append({
                "item_id": item.id,
                "item_code": item.code,
                "item_name": item.name,
                "uom_code": item.uom_code,
                "category_name": str(item.category_id) if item.category_id else None,
                "warehouse_id": warehouse_id,
                "warehouse_name": wh_name,
                "available_qty": avail_qty,
                "reorder_level": reorder_lvl,
                "min_order_qty": min_order,
                "suggested_order_qty": suggested,
                "lead_time_days": getattr(item, "lead_time_days", 7),
                "last_purchase_price": (
                    float(getattr(item, "purchase_price", 0) or 0)
                    if can_view_valuation else None
                ),
                "criticality": criticality or "HIGH",
            })

    return results


# ---------------- Reservations ----------------

async def list_reservations(db: AsyncSession, params: PageParams, item_id: int | None = None,
                            warehouse_id: int | None = None, status: str | None = None,
                            ref_type: str | None = None, ref_id: int | None = None, user=None) -> dict:
    stmt = select(Reservation)
    if user is not None:
        stmt = stmt.where(await scope_condition(
            db, user,
            owner_col=Reservation.created_by_id,
            project_col=Reservation.project_id,
            warehouse_col=Reservation.warehouse_id,
            warehouse_ids=await _warehouse_ids_for_user(db, user),
        ))
    if item_id:
        stmt = stmt.where(Reservation.item_id == item_id)
    if warehouse_id:
        stmt = stmt.where(Reservation.warehouse_id == warehouse_id)
    if status:
        stmt = stmt.where(Reservation.status == status)
    if ref_type:
        stmt = stmt.where(Reservation.ref_type == ref_type)
    if ref_id:
        stmt = stmt.where(Reservation.ref_id == ref_id)

    return await paginate(db, stmt.order_by(Reservation.created_at.desc()), params)


async def release_reservation_by_id(db: AsyncSession, reservation_id: int) -> dict:
    """Hand one reservation back. The columns are moved by `allocation`, which owns
    them (rule 7); this only decides that it should happen and reports the result."""
    res = await allocation.release_one(db, reservation_id)
    await db.commit()

    return {
        "reservation_id": res.id,
        "released_qty": float(res.quantity),
        "status": res.status,
    }


# ---------------- Live Availability ----------------

async def get_item_availability(db: AsyncSession, item_id: int, project_id: int | None = NO_PROJECT,
                                warehouse_id: int | None = None, user=None) -> dict:
    item = await db.get(Item, item_id)
    if not item:
        raise NotFoundError(f"Item {item_id} not found")

    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    stmt = _apply_warehouse_scope(
        select(Stock).where(Stock.item_id == item_id),
        Stock.warehouse_id,
        warehouse_ids,
    )
    if project_id is not None:
        stmt = stmt.where(Stock.project_id == project_id)

    stocks = list((await db.execute(stmt)).scalars().all())

    strategy = availability.pick_strategy_for(item)
    sorted_stocks = sorted(stocks, key=availability.sort_key(strategy))

    total_avail = sum((s.available_qty or Decimal("0") for s in stocks), Decimal("0"))
    total_res = sum((s.reserved_qty or Decimal("0") for s in stocks), Decimal("0"))
    # REQ_032: `transit_qty` is never written; what is on its way is read off the
    # consignments addressed to the points in scope.
    pipeline = await stock_pipeline(db, warehouse_ids=warehouse_ids, item_ids={item_id})
    total_transit = sum((v["incoming_qty"] for v in pipeline.values()), Decimal("0"))

    batches = [
        {
            "stock_id": s.id,
            "warehouse_id": s.warehouse_id,
            "warehouse_name": s.warehouse_name,
            "bin_id": s.bin_id,
            "bin_code": s.bin_code,
            "batch_id": s.batch_id,
            "batch_no": s.batch_no,
            "expiry_date": s.expiry_date,
            "project_id": s.project_id,
            "available_qty": float(s.available_qty or 0),
            "reserved_qty": float(s.reserved_qty or 0),
        }
        for s in sorted_stocks
    ]

    return {
        "item_id": item.id,
        "item_code": item.code,
        "item_name": item.name,
        "uom_code": item.uom_code,
        "total_available_qty": float(total_avail),
        "total_reserved_qty": float(total_res),
        "total_transit_qty": float(total_transit),
        "pick_strategy": strategy,
        "batches": batches,
    }


# ---------------- Ageing & Valuation ----------------

async def get_stock_ageing(
    db: AsyncSession, warehouse_id: int | None = None, user=None,
) -> dict:
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    stmt = _apply_warehouse_scope(
        select(Stock).where(Stock.available_qty > 0),
        Stock.warehouse_id,
        warehouse_ids,
    )

    stocks = list((await db.execute(stmt)).scalars().all())
    now_dt = utcnow()
    today_d = now_dt.date()

    rows = []
    b0_30, b31_60, b61_90, b90_plus = Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")

    for s in stocks:
        last_mvmt = _aware(s.last_movement_at) or now_dt
        days_in_stock = max((now_dt - last_mvmt).days, 0)

        if days_in_stock <= 30:
            age_b = "0-30"
            b0_30 += (s.available_qty or Decimal("0"))
        elif days_in_stock <= 60:
            age_b = "31-60"
            b31_60 += (s.available_qty or Decimal("0"))
        elif days_in_stock <= 90:
            age_b = "61-90"
            b61_90 += (s.available_qty or Decimal("0"))
        else:
            age_b = "90+"
            b90_plus += (s.available_qty or Decimal("0"))

        days_to_exp = None
        exp_b = None
        expiry_d = _as_date(s.expiry_date)
        if expiry_d:
            days_to_exp = (expiry_d - today_d).days
            if days_to_exp < 0:
                exp_b = "EXPIRED"
            elif days_to_exp <= 30:
                exp_b = "0-30"
            elif days_to_exp <= 60:
                exp_b = "31-60"
            elif days_to_exp <= 90:
                exp_b = "61-90"
            else:
                exp_b = "90+"

        rows.append({
            "stock_id": s.id,
            "item_id": s.item_id,
            "item_code": s.item_code,
            "item_name": s.item_name,
            "warehouse_id": s.warehouse_id,
            "warehouse_name": s.warehouse_name,
            "batch_no": s.batch_no,
            "expiry_date": expiry_d,
            "quantity": float(s.available_qty or 0),
            "days_in_stock": days_in_stock,
            "age_bucket": age_b,
            "days_to_expiry": days_to_exp,
            "expiry_bucket": exp_b,
        })

    return {
        "items": rows,
        "bucket_0_30_qty": float(b0_30),
        "bucket_31_60_qty": float(b31_60),
        "bucket_61_90_qty": float(b61_90),
        "bucket_90_plus_qty": float(b90_plus),
    }


async def get_stock_valuation(
    db: AsyncSession, warehouse_id: int | None = None, user=None,
) -> dict:
    """Moving average cost per item per warehouse based on items/stock."""
    if not await _can_view_valuation(db, user):
        raise PermissionError_("Missing permission: stock.valuation.view")
    warehouse_ids = await _scoped_warehouse_ids(db, user, warehouse_id)
    stmt = _apply_warehouse_scope(
        select(Stock).where(Stock.total_qty > 0),
        Stock.warehouse_id,
        warehouse_ids,
    )

    stocks = list((await db.execute(stmt)).scalars().all())
    val_rows = []
    total_portfolio_val = Decimal("0")

    # One lookup instead of one per row: the fallback cost is the only thing wanted
    # from mst_items here, and a 90-row balance meant 90 round trips.
    item_ids = {s.item_id for s in stocks}
    prices = dict((await db.execute(
        select(Item.id, Item.purchase_price).where(Item.id.in_(item_ids))
    )).all()) if item_ids else {}

    for s in stocks:
        # stk_balance.valuation_rate is the costed rate the GRN wrote and is what
        # every other screen multiplies by (the warehouse dashboard, the stock grid,
        # the balance summary). mst_items.purchase_price is only the fallback for a
        # row that was never costed — reading it FIRST is what made this screen
        # disagree with Inventory Overview on the same stock.
        cost = _d(s.valuation_rate) or _d(prices.get(s.item_id) or 0)
        stock_val = (s.total_qty or Decimal("0")) * cost
        total_portfolio_val += stock_val

        val_rows.append({
            "item_id": s.item_id,
            "item_code": s.item_code,
            "item_name": s.item_name,
            "uom_code": s.uom_code,
            "warehouse_id": s.warehouse_id,
            "warehouse_name": s.warehouse_name,
            "total_qty": float(s.total_qty or 0),
            "moving_avg_cost": float(cost),
            "total_stock_value": float(stock_val),
        })

    return {
        "items": val_rows,
        "total_portfolio_value": float(total_portfolio_val),
    }


async def get_near_expiry_alerts(
    db: AsyncSession, days: int = 90, user=None,
) -> list[dict]:
    warehouse_ids = await _scoped_warehouse_ids(db, user)
    cutoff = utcnow().date() + timedelta(days=days)
    today_date = utcnow().date()
    stmt = select(Stock).where(Stock.expiry_date.isnot(None), Stock.expiry_date >= today_date, Stock.expiry_date <= cutoff, Stock.available_qty > 0)
    stmt = _apply_warehouse_scope(stmt, Stock.warehouse_id, warehouse_ids)
    stocks = list((await db.execute(stmt.order_by(Stock.expiry_date.asc()))).scalars().all())

    today_d = utcnow().date()
    alerts = []
    for s in stocks:
        days_rem = (_as_date(s.expiry_date) - today_d).days
        alerts.append({
            "stock_id": s.id,
            "item_id": s.item_id,
            "item_code": s.item_code,
            "item_name": s.item_name,
            "warehouse_id": s.warehouse_id,
            "warehouse_name": s.warehouse_name,
            "batch_no": s.batch_no,
            "expiry_date": s.expiry_date,
            "days_to_expiry": days_rem,
            "quantity": float(s.available_qty or 0),
        })
    return alerts


# ---------------- STO (Stock Transfer Order) ----------------

async def sto_destinations(db: AsyncSession, from_warehouse_id: int, user) -> dict:
    """Where a direct STO from this point may go: same level, same parent, in scope.

    The exact set `create_sto` accepts, served so the dropdown offers nothing the save
    would refuse. A destination whose parent the reporting tree cannot name is still
    offered (and flagged), because the save does not refuse it either.
    """
    source = await db.get(Warehouse, from_warehouse_id)
    if source is None:
        raise NotFoundError("Source warehouse not found")
    visible = await _warehouse_ids_for_user(db, user)
    tier = locations.tier_of(source.warehouse_type)
    stmt = select(Warehouse).where(Warehouse.is_active.is_(True),
                                   Warehouse.id != source.id)
    if visible is not None:
        stmt = stmt.where(Warehouse.id.in_(visible or {0}))
    candidates = [w for w in (await db.execute(stmt.order_by(Warehouse.name))).scalars()
                  if locations.tier_of(w.warehouse_type) == tier]
    parents = await locations.parent_points(db, {source.id, *(w.id for w in candidates)})
    parent_ids = {p for p in parents.values() if p is not None}
    names = dict((await db.execute(
        select(Warehouse.id, Warehouse.name).where(Warehouse.id.in_(parent_ids or {0}))
    )).all())
    source_parent = parents.get(source.id)
    items = []
    for w in candidates:
        parent = parents.get(w.id)
        if source_parent is not None and parent is not None and parent != source_parent:
            continue
        items.append({
            "id": w.id, "code": w.code, "name": w.name,
            "warehouse_type": w.warehouse_type,
            "tier_label": locations.tier_label(tier),
            "parent_id": parent, "parent_name": names.get(parent),
            "parent_known": parent is not None,
        })
    return {
        "from_warehouse_id": source.id,
        "from_warehouse_name": source.name,
        "tier_label": locations.tier_label(tier),
        "parent_id": source_parent,
        "parent_name": names.get(source_parent),
        "items": items,
    }


class _ScopeView:
    """A resolved selection, read the way `org_scope.number_args` reads a document."""

    def __init__(self, scope: dict):
        self.department_name = None
        for key, value in scope.items():
            setattr(self, key, value)


async def create_sto(db: AsyncSession, data, user) -> StockTransferOrder:
    from_wh = await db.get(Warehouse, data.from_warehouse_id)
    to_wh = await db.get(Warehouse, data.to_warehouse_id)
    if not from_wh or not to_wh:
        raise NotFoundError("Source or destination warehouse not found")
    if from_wh.id == to_wh.id:
        raise ValidationError("A transfer needs two different stocking points")
    # Stock can only be sent from a point this login holds — tagged to it or under it.
    # The route's permission says "may transfer"; this says "from here".
    visible = await _warehouse_ids_for_user(db, user)
    if visible is not None and from_wh.id not in visible:
        raise PermissionError_(
            f"{from_wh.name} is not a stocking point you hold — a transfer can only be "
            "sent from your own point or one under you")
    # And TO a point inside the same data scope (the job profile's rung): an OE moves
    # stock between his own and his reportees' points, never into somebody else's.
    if visible is not None and to_wh.id not in visible:
        raise PermissionError_(
            f"{to_wh.name} is outside your data scope — a transfer can only go to a "
            "point you or your reporting line hold")
    # A transfer is a SIDEWAYS move on one level — LIP to LIP, MDP to MDP, warehouse to
    # warehouse. Up and down the chain is an indent / issue, not a transfer.
    if locations.tier_of(from_wh.warehouse_type) != locations.tier_of(to_wh.warehouse_type):
        raise ValidationError(
            f"{from_wh.name} and {to_wh.name} are on different levels. A transfer stays "
            "on one level: LIP to LIP, MDP to MDP, warehouse to warehouse.")
    # And between SIBLINGS — two points under the same parent (2026-10-29). Only
    # refused when BOTH parents are known and differ: a parent the reporting tree
    # cannot name is a gap in HCM, and refusing on it would strand a real transfer.
    parents = await locations.parent_points(db, {from_wh.id, to_wh.id})
    if (parents.get(from_wh.id) is not None and parents.get(to_wh.id) is not None
            and parents[from_wh.id] != parents[to_wh.id]):
        raise ValidationError(
            f"{from_wh.name} and {to_wh.name} sit under different parent points. A direct "
            "transfer goes between siblings of one parent; anything wider is an STR.")
    await _assert_sto_stock(db, from_wh.id, from_wh.name, data.items)

    # What this move IS comes from the two points, never from the request body, so a
    # cross-project transfer cannot be relabelled into something that skips approval.
    # Same-project stays PENDING_APPROVAL for the holder's own sign-off; crossing a
    # project boundary is what pulls in the Inventory Manager.
    kind = locations.classify(
        data.from_warehouse_id, from_wh.warehouse_type,
        data.to_warehouse_id, to_wh.warehouse_type,
    )
    gated = await locations.needs_inventory_manager(
        db, data.from_warehouse_id, data.to_warehouse_id,
    )
    logger.info(
        "STO %s -> %s classified as %s (inventory manager required: %s)",
        data.from_warehouse_id, data.to_warehouse_id, kind.value, gated,
    )

    # Whose paper it is on (2026-11-09): a direct STO selects all of it, opening on the
    # same defaults as everywhere else. No organisation named and none configured keeps
    # the old numbering, for callers that predate the number card.
    from app.platform.doc_numbering import scope as org_scope
    scope = None
    if getattr(data, "organization_id", None) or await org_scope.default_organisation(db):
        scope = await org_scope.resolve_selection(
            db, organization_id=data.organization_id or (
                await org_scope.default_organisation(db)).id,
            org_department_id=data.org_department_id, project_id=data.project_id,
            fiscal_year=data.fiscal_year)
    sto_no = (await next_number(db, "sto", **org_scope.number_args(
                  _ScopeView(scope))) if scope is not None
              else await next_number(db, "sto"))
    sto = StockTransferOrder(
        sto_no=sto_no,
        from_warehouse_id=data.from_warehouse_id,
        from_warehouse_name=from_wh.name,
        to_warehouse_id=data.to_warehouse_id,
        to_warehouse_name=to_wh.name,
        from_project_id=data.from_project_id or NO_PROJECT,
        to_project_id=data.to_project_id or NO_PROJECT,
        status=STOStatus.PENDING_APPROVAL.value,
        requested_by_id=getattr(user, "id", None),
        requested_by_name=getattr(user, "full_name", None),
        # The derived kind and the gate are recorded in the remark rather than in a
        # new column: no schema change, and the reason a transfer needed the Inventory
        # Manager stays readable on the document long after the tagging has moved on.
        remarks=" · ".join(filter(None, (
            data.remarks,
            f"[{kind.value}]",
            "Inventory Manager approval required (crosses projects)" if gated else None,
        ))) or None,
    )
    if scope is not None:
        org_scope.stamp_with_project(sto, scope)
    db.add(sto)
    await db.flush()

    for item_data in data.items:
        item = await db.get(Item, item_data.item_id)
        db.add(StockTransferOrderItem(
            sto_id=sto.id,
            item_id=item_data.item_id,
            item_code=item.code if item else None,
            item_name=item.name if item else None,
            uom_code=item.uom_code if item else None,
            requested_qty=_d(item_data.requested_qty),
            remarks=item_data.remarks,
            # The brand / variant / model to transfer, when one is picked (2026-10-23).
            **(await combinations.resolve(db, item_data.item_id, item_data,
                                          label=item.code if item else "")
               if item_data.brand_id else dict(combinations.NONE)),
        ))

    await db.flush()
    # Ask the engine, if — and only if — this project configured a Stock Transfer
    # chain on Settings > Approval Flow. `STOCK_TRANSFER` was configurable there and
    # never submitted anywhere, so a chain saved against it was written and never read.
    #
    # Guarded the same way `dispatch_consignment` is: no chain configured (which is
    # every project today) and this is a no-op, the STO stays PENDING_APPROVAL and
    # `approve_sto` decides it exactly as it always has.
    await _start_sto_approval(db, sto, user)
    await db.commit()
    await db.refresh(sto)
    if sto.status == STOStatus.APPROVED.value:
        sto_id = sto.id   # a failed hook rolls back and expires the row
        await hooks.fire_sto_approved(db, sto, user)
        sto = await get_sto(db, sto_id)
    return sto


async def _assert_sto_stock(db: AsyncSession, warehouse_id: int, warehouse_name: str | None,
                            lines) -> None:
    """Refuse a transfer the source point cannot give (2026-10-28).

    Approving a direct STO drafts its material issue at the source, and the issue
    refuses a line asking for more than the point can give. That refusal happened
    INSIDE the post-approval hook, where it is swallowed by design — so the transfer
    was approved, no issue was drafted, and it sat at "To issue" with nothing anyone
    could act on. Asked here instead, at raising and again at approving, the person
    pressing the button is told why, and nothing is half done.

    Free stock only (`available_qty`, every batch and location): what is reserved for
    somebody else is not this transfer's to send. The brand / variant / model counts
    when the line names one."""
    short: list[str] = []
    for line in lines:
        stmt = select(func.coalesce(func.sum(Stock.available_qty), 0)).where(
            Stock.item_id == line.item_id, Stock.warehouse_id == warehouse_id)
        for column in ("brand_id", "variant_id", "model_id"):
            value = getattr(line, column, None)
            if value:
                stmt = stmt.where(getattr(Stock, column) == value)
        free = _d(await db.scalar(stmt))
        wanted = _d(getattr(line, "requested_qty", 0))
        if wanted > free:
            item = await db.get(Item, line.item_id)
            short.append(f"{getattr(item, 'code', None) or line.item_id} asks for "
                         f"{wanted.normalize():f}, {free.normalize():f} free")
    if short:
        raise ValidationError(
            f"{warehouse_name or 'The source point'} cannot give this transfer: "
            + "; ".join(short) + ". Reduce the quantity, or transfer from a point "
            "that holds it.")


async def _sto_ladder(db: AsyncSession, sto: StockTransferOrder, user):
    """The configured Stock Transfer chain for this STO, or None."""
    from app.platform.workflow import ladder as wf_ladder

    position_id = getattr(user, "active_position_id", None)
    project_id = sto.from_project_id or None
    if project_id is None:
        project_id, _name = await wf_ladder.project_for(db, position_id, user)
    raiser_role_id = await wf_ladder.role_of_position(db, position_id)
    return await wf_ladder.find_ladder(
        db, project_id, DocType.STOCK_TRANSFER.value, raiser_role_id)


async def _start_sto_approval(db: AsyncSession, sto: StockTransferOrder, user) -> None:
    if await _sto_ladder(db, sto, user) is None:
        return
    position_id = getattr(user, "active_position_id", None)
    instance = await engine.start(
        db, DocType.STOCK_TRANSFER.value, sto.id,
        {
            "doc_no": sto.sto_no,
            "doc_summary": f"Stock transfer {sto.sto_no}",
            "requester_position_id": position_id,
            "project_id": sto.from_project_id or None,
            "from_warehouse_id": sto.from_warehouse_id,
            "to_warehouse_id": sto.to_warehouse_id,
        },
        user,
    )
    if instance.status == InstanceStatus.APPROVED.value:
        # Top of the chain, or "no approval needed": approved the moment it is raised.
        sto.status = STOStatus.APPROVED.value
        sto.approved_by_name = getattr(user, "full_name", None)
        sto.approved_at = utcnow()


async def get_sto(db: AsyncSession, sto_id: int, user=None) -> StockTransferOrder:
    sto = (await db.execute(
        select(StockTransferOrder)
        # .items is lazy, and dispatch/receive both walk it. Without this the walk
        # raises MissingGreenlet under async and the screen only ever showed
        # "The action failed", so no transfer could be dispatched at all.
        .options(selectinload(StockTransferOrder.items))
        .where(
            StockTransferOrder.id == sto_id,
            # Same scope the list applies. A document hidden from the list must
            # not be readable by putting its id in the URL.
            await _sto_visibility(db, user) if user is not None else true(),
        )
    )).scalar_one_or_none()
    if not sto:
        raise NotFoundError(f"STO {sto_id} not found")
    await _decorate_sto_stages(db, [sto])
    return sto


#: Where an issue-executed STO has got to, read off its material issue — never stored
#: on the STO, so a posting, a gate-out or an acknowledgement moves it by existing.
#: Keys are `out_issues.status` values (warehouse's enum; inventory may not import it).
_STO_STAGE_BY_ISSUE = {
    "DRAFT": "TO_ISSUE", "PENDING_APPROVAL": "TO_ISSUE", "APPROVED": "TO_ISSUE",
    "ISSUED": "ISSUED", "DISPATCHED": "IN_TRANSIT", "ACKNOWLEDGED": "RECEIVED",
    "PARTIALLY_RETURNED": "RECEIVED", "RETURNED": "RECEIVED",
    "REJECTED": "CANCELLED", "CANCELLED": "CANCELLED",
    # Split into per-floor children: still being issued, then issued.
    "SPLIT": "TO_ISSUE", "CLOSED": "ISSUED",
}


async def _decorate_sto_stages(db: AsyncSession, rows) -> None:
    """Stamp `issue_status` and `stage` on each STO, in one query for the page."""
    from sqlalchemy import column, table

    issues = table("out_issues", column("id"), column("status"),
                   column("parent_issue_id"))
    ids = {r.issue_id for r in rows if getattr(r, "issue_id", None)}
    status_by_id = dict((await db.execute(
        select(issues.c.id, issues.c.status).where(issues.c.id.in_(ids))
    )).all()) if ids else {}
    # A split parent stops moving once its floor pieces carry the goods: it rolls up
    # to CLOSED when they are posted and never sees DISPATCHED or ACKNOWLEDGED. The
    # STO is as far along as its LEAST advanced live piece.
    split = {i for i, st in status_by_id.items() if st in ("SPLIT", "CLOSED")}
    child_stages: dict[int, list[str]] = {}
    if split:
        for parent_id, child_status in (await db.execute(
            select(issues.c.parent_issue_id, issues.c.status)
            .where(issues.c.parent_issue_id.in_(split))
        )).all():
            stage = _STO_STAGE_BY_ISSUE.get(child_status or "", "TO_ISSUE")
            if stage != "CANCELLED":
                child_stages.setdefault(parent_id, []).append(stage)
    for r in rows:
        issue_status = status_by_id.get(r.issue_id) if r.issue_id else None
        r.issue_status = issue_status
        if r.status != STOStatus.APPROVED.value or not r.issue_id:
            r.stage = r.status
        elif child_stages.get(r.issue_id):
            r.stage = min(child_stages[r.issue_id], key=_STO_STAGE_ORDER.index)
        else:
            r.stage = _STO_STAGE_BY_ISSUE.get(issue_status or "", "TO_ISSUE")


_STO_STAGE_ORDER = ["TO_ISSUE", "ISSUED", "IN_TRANSIT", "RECEIVED"]


async def _sto_visibility(db: AsyncSession, user):
    """The raiser, or anybody holding either end of the move."""
    visible = await _warehouse_ids_for_user(db, user)
    owner = await scope_condition(db, user, owner_col=StockTransferOrder.requested_by_id)
    if visible is None:
        return true()
    ids = visible or {0}
    return or_(owner,
               StockTransferOrder.from_warehouse_id.in_(ids),
               StockTransferOrder.to_warehouse_id.in_(ids))


async def list_stos(db: AsyncSession, params: PageParams, status: str | None = None,
                    user=None, *, kind: str | None = None, search: str | None = None,
                    str_id: int | None = None, from_warehouse_id: int | None = None,
                    to_warehouse_id: int | None = None, date_from: date | None = None,
                    date_to: date | None = None, origin: str | None = None) -> dict:
    # A field return rides on `inv_sto` too, under `returns.enums.MARKER` (read as a
    # literal: returns sits after inventory in the chain). It has its own screens and
    # ledger, and listing it here read as a transfer nobody raised.
    stmt = select(StockTransferOrder).where(
        func.coalesce(StockTransferOrder.remarks, "").notlike("[STOCK_RETURN]%"))
    if user is not None:
        stmt = stmt.where(await _sto_visibility(db, user))
    if kind:
        stmt = stmt.where(StockTransferOrder.doc_kind == kind)
    if status:
        stmt = stmt.where(StockTransferOrder.status == status)
    if str_id:
        stmt = stmt.where(StockTransferOrder.str_id == str_id)
    # DIRECT = raised on its own; STR = produced by serving a request.
    if origin == "DIRECT":
        stmt = stmt.where(StockTransferOrder.str_id.is_(None))
    elif origin == "STR":
        stmt = stmt.where(StockTransferOrder.str_id.is_not(None))
    if from_warehouse_id:
        stmt = stmt.where(StockTransferOrder.from_warehouse_id == from_warehouse_id)
    if to_warehouse_id:
        stmt = stmt.where(StockTransferOrder.to_warehouse_id == to_warehouse_id)
    if date_from:
        stmt = stmt.where(StockTransferOrder.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        stmt = stmt.where(StockTransferOrder.created_at
                          < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(
            StockTransferOrder.sto_no.ilike(like),
            StockTransferOrder.str_no.ilike(like),
            StockTransferOrder.issue_no.ilike(like),
            StockTransferOrder.from_warehouse_name.ilike(like),
            StockTransferOrder.to_warehouse_name.ilike(like),
        ))
    # By id, not created_at: unique and the insert order (see CLAUDE.md on sorting).
    page = await paginate(db, stmt.order_by(StockTransferOrder.id.desc()), params)
    await _decorate_sto_stages(db, page["items"])
    return page


async def approve_sto(db: AsyncSession, sto_id: int, user,
                      comments: str = "") -> StockTransferOrder:
    """Approve a transfer — through the engine when a chain governs it.

    Without a configured chain this is what it always was: anyone holding the
    permission signs, in one step. With one, the engine decides whether THIS caller is
    on the current rung and whether any rungs remain, and the STO only becomes APPROVED
    when the chain is finished (rule 8 — the engine owns the chain, the module owns the
    document status).
    """
    sto = await get_sto(db, sto_id)
    if sto.status != STOStatus.PENDING_APPROVAL.value:
        raise ValidationError(f"STO is in status {sto.status}, cannot approve")
    # Stock moves on while a transfer waits for its signature: asked again here, so an
    # approval never signs a transfer its issue would then refuse to draft.
    if sto.doc_kind == STO_KIND_TRANSFER and not sto.issue_id and not sto.str_id:
        await _assert_sto_stock(db, sto.from_warehouse_id, sto.from_warehouse_name, sto.items)

    instance = await engine_instance_for(db, DocType.STOCK_TRANSFER.value, sto.id)
    if instance is not None and instance.status == InstanceStatus.IN_PROGRESS.value:
        instance = await engine.act(
            db, DocType.STOCK_TRANSFER.value, sto.id,
            ApprovalAction.APPROVED.value, user, comments,
            {"requester_position_id": getattr(user, "active_position_id", None)},
        )
        if instance.status != InstanceStatus.APPROVED.value:
            # More rungs above; the STO waits where it is.
            await db.commit()
            await db.refresh(sto)
            return sto

    sto.status = STOStatus.APPROVED.value
    sto.approved_by_name = getattr(user, "full_name", None)
    sto.approved_at = utcnow()
    await db.commit()
    await db.refresh(sto)
    # The approval is committed; drafting the material issue at the source point is
    # its consequence (warehouse, registered on the hook — rule 5). A hook that fails
    # rolls back and expires the row, so its id is read first.
    await hooks.fire_sto_approved(db, sto, user)
    return await get_sto(db, sto_id)


async def reject_sto(db: AsyncSession, sto_id: int, user,
                     comments: str = "") -> StockTransferOrder:
    """Refuse a transfer. Through the engine when a chain governs it."""
    sto = await get_sto(db, sto_id)
    if sto.status != STOStatus.PENDING_APPROVAL.value:
        raise ValidationError(f"STO is in status {sto.status}, cannot reject")
    comments = (comments or "").strip()
    if not comments:
        raise ValidationError("Say why the transfer is being rejected")
    instance = await engine_instance_for(db, DocType.STOCK_TRANSFER.value, sto.id)
    if instance is not None and instance.status == InstanceStatus.IN_PROGRESS.value:
        await engine.act(
            db, DocType.STOCK_TRANSFER.value, sto.id,
            ApprovalAction.REJECTED.value, user, comments,
            {"requester_position_id": getattr(user, "active_position_id", None)},
        )
    sto.status = STOStatus.REJECTED.value
    sto.remarks = " · ".join(filter(None, (sto.remarks, f"Rejected: {comments}")))
    await write_audit(
        db, entity="inv_sto", entity_id=sto.id, entity_no=sto.sto_no,
        action=AuditAction.UPDATE, actor=user,
        before={"status": STOStatus.PENDING_APPROVAL.value},
        after={"status": sto.status}, summary="Rejected stock transfer",
    )
    await db.commit()
    return await get_sto(db, sto.id)


async def engine_instance_for(db: AsyncSession, doc_type: str, doc_id: int):
    """The live approval on a document, or None. Read-only — never starts one."""
    from app.platform.workflow.models import Instance as WfInstance

    return (await db.execute(
        select(WfInstance)
        .where(WfInstance.doc_type == doc_type, WfInstance.doc_id == doc_id)
        .order_by(WfInstance.id.desc())
    )).scalars().first()


async def dispatch_sto(db: AsyncSession, sto_id: int, user) -> StockTransferOrder:
    """Take transfer stock out of the source when it physically leaves."""
    sto = await get_sto(db, sto_id)
    if sto.issue_id or sto.str_id:
        raise ValidationError(
            f"{sto.sto_no} is executed by its material issue {sto.issue_no or ''} — "
            "post the issue and dispatch its consignment instead")
    if sto.status != STOStatus.APPROVED.value:
        raise ValidationError(f"STO is in status {sto.status}, cannot dispatch")

    for sto_item in sto.items:
        sto_item.dispatched_qty = sto_item.requested_qty
        drawn = await move_stock_out(
            db, item_id=sto_item.item_id, qty=sto_item.dispatched_qty,
            ref_type=RefType.STO.value, ref_id=sto.id, ref_no=sto.sto_no, user=user,
            warehouse_id=sto.from_warehouse_id, project_id=sto.from_project_id,
            brand_id=sto_item.brand_id or None, variant_id=sto_item.variant_id,
            model_id=sto_item.model_id,
        )
        # Named nothing but drew one brand / variant / model: say so on the line, so
        # the receiving end lands what was actually sent (2026-10-23).
        if not sto_item.brand_id and (one := single_combination(drawn)):
            for key, value in one.items():
                setattr(sto_item, key, value)

    sto.status = STOStatus.DISPATCHED.value
    sto.dispatched_at = utcnow()
    await db.commit()
    await db.refresh(sto)
    return sto


async def receive_sto(db: AsyncSession, sto_id: int, user) -> StockTransferOrder:
    """Credit the destination when the dispatched transfer is received."""
    sto = await get_sto(db, sto_id)
    if sto.issue_id or sto.str_id:
        raise ValidationError(
            f"{sto.sto_no} is received by acknowledging its consignment")
    if sto.status != STOStatus.DISPATCHED.value:
        raise ValidationError(f"STO is in status {sto.status}, cannot receive")

    for sto_item in sto.items:
        qty = sto_item.dispatched_qty or sto_item.requested_qty
        sto_item.received_qty = qty
        await move_stock(
            db, item_id=sto_item.item_id, qty=qty, direction=StockDirection.IN.value,
            ref_type=RefType.STO.value, ref_id=sto.id, ref_no=sto.sto_no, user=user,
            warehouse_id=sto.to_warehouse_id, project_id=sto.to_project_id,
            brand_id=sto_item.brand_id or 0, variant_id=sto_item.variant_id or 0,
            model_id=sto_item.model_id or 0,
        )

    sto.status = STOStatus.RECEIVED.value
    sto.received_at = utcnow()
    await db.commit()
    await db.refresh(sto)
    return sto


# ---------------- Cycle Count ----------------

async def create_cycle_count(db: AsyncSession, data, user) -> CycleCount:
    wh = await db.get(Warehouse, data.warehouse_id)
    if not wh:
        raise NotFoundError(f"Warehouse {data.warehouse_id} not found")

    count_no = await next_number(db, "cc")
    cc = CycleCount(
        count_no=count_no,
        warehouse_id=data.warehouse_id,
        warehouse_name=wh.name,
        count_date=data.count_date,
        status=CycleCountStatus.PLANNED.value,
        planned_by_name=getattr(user, "full_name", None),
        remarks=data.remarks,
    )
    db.add(cc)
    await db.flush()

    # Populate snapshot quantities from Stock
    stock_stmt = select(Stock).where(Stock.warehouse_id == data.warehouse_id)
    if data.item_ids:
        stock_stmt = stock_stmt.where(Stock.item_id.in_(data.item_ids))
    stocks = list((await db.execute(stock_stmt)).scalars().all())

    for s in stocks:
        db.add(CycleCountItem(
            cycle_count_id=cc.id,
            item_id=s.item_id,
            item_code=s.item_code,
            item_name=s.item_name,
            uom_code=s.uom_code,
            bin_id=s.bin_id,
            batch_id=s.batch_id,
            snapshot_qty=s.available_qty or Decimal("0"),
        ))

    await db.commit()
    await db.refresh(cc)
    return cc


async def get_cycle_count(db: AsyncSession, cc_id: int, user=None) -> CycleCount:
    cc = (await db.execute(
        select(CycleCount).where(
            CycleCount.id == cc_id,
            # Same scope the list applies. A document hidden from the list must
            # not be readable by putting its id in the URL.
            await scope_condition(
                db, user,
                warehouse_col=CycleCount.warehouse_id,
                warehouse_ids=await _warehouse_ids_for_user(db, user),
            ) if user is not None else true(),
        )
    )).scalar_one_or_none()
    if not cc:
        raise NotFoundError(f"Cycle count {cc_id} not found")
    return cc


async def list_cycle_counts(db: AsyncSession, params: PageParams, warehouse_id: int | None = None,
                           status: str | None = None, user=None) -> dict:
    stmt = select(CycleCount)
    if user is not None:
        stmt = stmt.where(await scope_condition(
            db, user,
            warehouse_col=CycleCount.warehouse_id,
            warehouse_ids=await _warehouse_ids_for_user(db, user),
        ))
    if warehouse_id:
        stmt = stmt.where(CycleCount.warehouse_id == warehouse_id)
    if status:
        stmt = stmt.where(CycleCount.status == status)
    return await paginate(db, stmt.order_by(CycleCount.created_at.desc()), params)


async def update_cycle_count(db: AsyncSession, cc_id: int, data, user) -> CycleCount:
    cc = await get_cycle_count(db, cc_id)
    if cc.status not in (CycleCountStatus.PLANNED.value,
                         CycleCountStatus.IN_PROGRESS.value):
        raise ValidationError(f"Cycle count is in status {cc.status}, cannot update")

    cc.status = CycleCountStatus.IN_PROGRESS.value
    if data.remarks:
        cc.remarks = data.remarks

    item_map = {item.id: item for item in cc.items}
    for item_upd in data.items:
        cc_item = item_map.get(item_upd.id)
        if cc_item:
            cc_item.counted_qty = _d(item_upd.counted_qty)
            cc_item.variance_qty = cc_item.counted_qty - (cc_item.snapshot_qty or Decimal("0"))
            if item_upd.remarks:
                cc_item.remarks = item_upd.remarks

    await db.commit()
    await db.refresh(cc)
    return cc


async def post_cycle_count(db: AsyncSession, cc_id: int, user) -> CycleCount:
    """Post cycle count variances as stock adjustments via move_stock()."""
    cc = await get_cycle_count(db, cc_id)
    if cc.status != CycleCountStatus.IN_PROGRESS.value:
        raise ValidationError(f"Cycle count is in status {cc.status}, must be IN_PROGRESS to post")

    for item in cc.items:
        if item.counted_qty is None:
            continue
        variance = item.variance_qty or Decimal("0")
        if variance == Decimal("0"):
            continue

        direction = StockDirection.IN.value if variance > 0 else StockDirection.OUT.value
        qty = abs(variance)

        common = dict(ref_type=RefType.CYCLE_COUNT.value, ref_id=cc.id,
                      ref_no=cc.count_no, user=user, warehouse_id=cc.warehouse_id)
        if direction == StockDirection.OUT.value:
            # Off whatever brand / variant / model stands at the spot (2026-10-23):
            # a count says how many are missing, not which brand.
            await move_stock_out(db, item_id=item.item_id, qty=qty, bin_id=item.bin_id,
                                 batch_id=item.batch_id, **common)
        else:
            await move_stock(db, item_id=item.item_id, qty=qty, direction=direction,
                             bin_id=item.bin_id, batch_id=item.batch_id, **common)

    cc.status = CycleCountStatus.COMPLETED.value
    cc.posted_by_name = getattr(user, "full_name", None)
    cc.posted_at = utcnow()
    await db.commit()
    await db.refresh(cc)
    return cc


# ---------------- Overview KPIs ----------------

async def get_overview_kpis(db: AsyncSession, user=None) -> dict:
    warehouse_ids = await _scoped_warehouse_ids(db, user)
    can_view_valuation = await _can_view_valuation(db, user)
    tot_val = None
    if can_view_valuation:
        val = await get_stock_valuation(db, user=user)
        tot_val = val["total_portfolio_value"]

    reorder = await get_stock_replenishment(db, user=user)
    items_below_reorder = len(reorder)

    exp30 = len(await get_near_expiry_alerts(db, 30, user=user))
    exp60 = len(await get_near_expiry_alerts(db, 60, user=user))
    exp90 = len(await get_near_expiry_alerts(db, 90, user=user))

    available_stmt = _apply_warehouse_scope(
        select(func.coalesce(func.sum(Stock.available_qty), 0)),
        Stock.warehouse_id,
        warehouse_ids,
    )
    reserved_stmt = _apply_warehouse_scope(
        select(func.coalesce(func.sum(Stock.reserved_qty), 0)),
        Stock.warehouse_id,
        warehouse_ids,
    )
    tot_avail = float((await db.execute(available_stmt)).scalar() or 0)
    tot_res = float((await db.execute(reserved_stmt)).scalar() or 0)

    # Dead stock: available > 0 and last_movement_at < today - 60 days
    cutoff_date = utcnow() - timedelta(days=60)
    dead_stmt = select(func.count(Stock.id)).where(Stock.available_qty > 0, or_(Stock.last_movement_at.is_(None), Stock.last_movement_at < cutoff_date))
    dead_stmt = _apply_warehouse_scope(
        dead_stmt, Stock.warehouse_id, warehouse_ids,
    )
    dead_count = int((await db.execute(dead_stmt)).scalar() or 0)

    return {
        "total_stock_value": tot_val,
        "items_below_reorder": items_below_reorder,
        "near_expiry_30_days": exp30,
        "near_expiry_60_days": exp60,
        "near_expiry_90_days": exp90,
        "total_reserved_qty": tot_res,
        "total_available_qty": tot_avail,
        "dead_stock_count": dead_count,
    }


