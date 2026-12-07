"""Inward corrections: take stock back off an inward that booked in more than was there
(2026-12-02).

A goods receipt that has posted to stock could not be cancelled ("raise a purchase
return instead"), and a stock audit starts from a SHELF, not from the document the
goods came in on. So when a store booked in 100 and only 80 were on the pallet, nobody
could say "that inward was wrong" — the 20 could only be written off as a shortage,
leaving the receipt, the order and the vendor's paperwork still saying 100.

An inward correction starts from the inward. It is a STOCK AUDIT (reason
`INWARD_CORRECTION`) that names the receipt it corrects, so it reuses everything an
audit already is: the approver chain, the per-lot code picks, the stock-out through
`move_stock_out`, the ledger and the audit row. What this module adds:

  * the WORKLIST — posted inwards, oldest first, with what each line still has in the
    warehouse and so can still give back;
  * the PLAN — for one inward, the audit's lines, spread over the bins where that
    stock actually sits;
  * a VALIDATOR (`ON_ADJUSTMENT_SOURCE`) — a correction may not take more off a line
    than it booked in, less what other corrections are already waiting to take;
  * a POST HOOK (`ON_ADJUSTMENT_OUT`) — when the audit is signed and posts, the
    receipt line, the receipt and the purchase order follow the stock.

"Stock" means what is STILL IN THE WAREHOUSE. Goods that were issued, transferred or
written off have left; they are not this inward's to give back, so a line can never be
corrected by more than the shelf holds. Cancelling a whole inward is therefore only
possible while every line of it is still entirely on the shelf.

What a line can give back (`adjustable_qty`) is the smaller of what it booked in (net
of anything already corrected or claimed) and what the warehouse holds of that item and
batch. Stock is kept per item + batch + location, not per inward, so two inwards of the
same unbatched item share one pool: each shows the pool, and the audit's own check
against the shelf stops two corrections drawing the same units.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, PermissionError_, ValidationError
from app.core.pagination import PageParams, paginate
from app.modules.inventory.enums import AdjustmentStatus
from app.modules.inventory.models import Stock, StockAdjustment, StockAdjustmentItem
from app.modules.inventory.service import warehouse_ids_for_user
from app.modules.warehouse import audit_writeoff
from app.modules.warehouse import models as m
from app.modules.warehouse.enums import ReceiptStatus, ReceiptType
from app.platform.settings.service import write_audit
from app.shared.enums import AdjustmentReason, AuditAction

ZERO = Decimal("0")

#: Inwards a correction applies to. A TRANSFER / DISPATCH receipt is stock another point
#: sent; its quantity is the sender's issue, and "correcting" it here would leave the two
#: points' books disagreeing. A RETURN is a customer-side document. Both stay out.
CORRECTABLE_TYPES = (ReceiptType.PURCHASE.value, ReceiptType.DIRECT.value)

MODE_CANCEL = "cancel"
MODE_ADJUST = "adjust"

SOURCE_TYPE = "RECEIPT"
REASON = AdjustmentReason.INWARD_CORRECTION.value


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def _fmt(qty: Decimal) -> str:
    return f"{qty.normalize():f}" if qty == qty.to_integral_value() else f"{qty:g}"


# --------------------------------------------------------------------------- #
#  The two rules that decide everything, kept pure so they are tested on their own
# --------------------------------------------------------------------------- #

def adjustable_qty(accepted, claimed, on_shelf) -> Decimal:
    """What one inward line can still give back.

    `accepted` is what the line booked in and still carries (corrections already posted
    have lowered it), `claimed` what corrections waiting for approval will take, and
    `on_shelf` what the warehouse holds of that item and batch. Never negative: a shelf
    already emptier than the line says nothing is left to give back.
    """
    return max(ZERO, min(_d(accepted) - _d(claimed), _d(on_shelf)))


def spread(requested, lots: list[dict], prefer_bin_id: int = 0) -> list[Decimal]:
    """Spread a quantity over the lots the stock sits in, one figure per lot (same order).

    The location the inward was put away to comes first — that is where the goods this
    document brought in are most likely still standing — then the lots holding most, so a
    correction touches as few locations as it can. A lot is never asked for more than it
    holds. Whatever the lots cannot hold is left unallocated; the caller checks.
    """
    remaining = _d(requested)
    out = [ZERO] * len(lots)
    order = sorted(
        range(len(lots)),
        key=lambda i: (0 if prefer_bin_id and int(lots[i].get("bin_id") or 0) == prefer_bin_id else 1,
                       -_d(lots[i].get("system_qty")), i),
    )
    for i in order:
        if remaining <= ZERO:
            break
        take = min(remaining, _d(lots[i].get("system_qty")))
        if take > ZERO:
            out[i] = take
            remaining -= take
    return out


# --------------------------------------------------------------------------- #
#  Reading what an inward has, and what is claimed on it
# --------------------------------------------------------------------------- #

async def _open_claims(db: AsyncSession, line_ids: list[int]) -> dict[int, Decimal]:
    """`{receipt line id: quantity corrections still waiting for approval will take}`.

    A correction being signed is a claim on the line, exactly as a draft receipt is a
    claim on an order: two people correcting one inward must not each be offered the
    whole of it. Rejecting the correction releases the claim, because only PENDING
    ones are counted — an approved one has already posted and lowered the line itself.
    """
    if not line_ids:
        return {}
    rows = (await db.execute(
        select(StockAdjustmentItem.source_line_id, func.sum(StockAdjustmentItem.quantity))
        .join(StockAdjustment, StockAdjustment.id == StockAdjustmentItem.adjustment_id)
        .where(StockAdjustment.reason == REASON,
               StockAdjustment.status == AdjustmentStatus.PENDING_APPROVAL.value,
               StockAdjustmentItem.source_line_id.in_(line_ids))
        .group_by(StockAdjustmentItem.source_line_id))).all()
    return {int(r[0]): _d(r[1]) for r in rows}


class _Pools:
    """What the warehouse holds, by item + batch (+ brand / variant / model)."""

    def __init__(self, rows):
        self.exact: dict[tuple, Decimal] = defaultdict(lambda: ZERO)
        self.any: dict[tuple, Decimal] = defaultdict(lambda: ZERO)
        for wh, item, batch, brand, variant, model, qty in rows:
            qty = _d(qty)
            self.exact[(wh, item, batch, brand, variant, model)] += qty
            self.any[(wh, item, batch)] += qty

    def of(self, warehouse_id: int, line) -> Decimal:
        wh, item, batch = int(warehouse_id), int(line.item_id), int(line.batch_id or 0)
        if line.combination_any:
            return self.any[(wh, item, batch)]
        return self.exact[(wh, item, batch, int(line.brand_id or 0),
                           int(line.variant_id or 0), int(line.model_id or 0))]


async def _shelf_pools(db: AsyncSession, pairs: list[tuple[int, m.ReceiptItem]]) -> _Pools:
    if not pairs:
        return _Pools([])
    wh_ids = {int(w) for w, _ in pairs}
    item_ids = {int(line.item_id) for _, line in pairs}
    rows = (await db.execute(
        select(Stock.warehouse_id, Stock.item_id, Stock.batch_id, Stock.brand_id,
               Stock.variant_id, Stock.model_id, func.sum(Stock.total_qty))
        .where(Stock.warehouse_id.in_(wh_ids), Stock.item_id.in_(item_ids))
        .group_by(Stock.warehouse_id, Stock.item_id, Stock.batch_id, Stock.brand_id,
                  Stock.variant_id, Stock.model_id))).all()
    return _Pools([(int(r[0]), int(r[1]), int(r[2] or 0), int(r[3] or 0), int(r[4] or 0),
                    int(r[5] or 0), r[6]) for r in rows])


def _line_view(line: m.ReceiptItem, claimed: Decimal, on_shelf: Decimal) -> dict:
    accepted = _d(line.accepted_qty)
    return {
        "line_id": line.id, "line_no": line.line_no,
        "item_id": line.item_id, "item_code": line.item_code, "item_name": line.item_name,
        "uom_code": line.uom_code,
        "batch_id": int(line.batch_id or 0), "batch_no": line.batch_no,
        "bin_code": line.bin_code,
        "brand_name": line.brand_name, "variant_name": line.variant_name,
        "model_name": line.model_name,
        # What the inward still carries, what has already been corrected off it, what
        # corrections waiting for approval will take, and what the warehouse holds.
        "accepted_qty": float(accepted),
        "corrected_qty": float(_d(line.corrected_qty)),
        "pending_qty": float(claimed),
        "on_shelf_qty": float(on_shelf),
        "adjustable_qty": float(adjustable_qty(accepted, claimed, on_shelf)),
        "issued_or_moved_qty": float(max(ZERO, accepted - claimed - on_shelf)),
    }


def _can_cancel(views: list[dict]) -> tuple[bool, str | None]:
    """A whole inward may be cancelled only while every line of it is entirely on the
    shelf and nothing else is waiting on it."""
    for v in views:
        if v["accepted_qty"] <= 0:
            continue
        if v["pending_qty"] > 0:
            return False, (f"{v['item_code']}: a correction of {_fmt(_d(v['pending_qty']))} is "
                           "already waiting for approval.")
        if v["adjustable_qty"] + 1e-9 < v["accepted_qty"]:
            return False, (f"{v['item_code']}: only {_fmt(_d(v['adjustable_qty']))} of "
                           f"{_fmt(_d(v['accepted_qty']))} is still in the warehouse — the rest "
                           "has been issued or moved. Adjust the quantity instead.")
    if not any(v["accepted_qty"] > 0 for v in views):
        return False, "Nothing on this inward is left to cancel."
    return True, None


def _receipt_view(receipt: m.Receipt, views: list[dict]) -> dict:
    can_cancel, why_not = _can_cancel(views)
    return {
        "receipt_id": receipt.id, "grn_no": receipt.grn_no, "grn_date": receipt.grn_date,
        "receipt_type": receipt.receipt_type, "status": receipt.status,
        "po_id": receipt.po_id, "po_no": receipt.po_no,
        "vendor_name": receipt.vendor_name, "invoice_no": receipt.invoice_no,
        "warehouse_id": receipt.warehouse_id, "warehouse_name": receipt.warehouse_name,
        "total_accepted_qty": float(_d(receipt.total_accepted_qty)),
        "adjustable_total": sum(v["adjustable_qty"] for v in views),
        "can_cancel": can_cancel, "cancel_blocked_reason": why_not,
        "lines": views,
    }


async def _lines_of(db: AsyncSession, receipt_ids: list[int]) -> list[m.ReceiptItem]:
    return list((await db.execute(
        select(m.ReceiptItem).where(m.ReceiptItem.receipt_id.in_(receipt_ids))
        .order_by(m.ReceiptItem.receipt_id, m.ReceiptItem.line_no))).scalars().all())


# --------------------------------------------------------------------------- #
#  The worklist: posted inwards, oldest first
# --------------------------------------------------------------------------- #

async def worklist(db: AsyncSession, params: PageParams, user, *,
                   warehouse_id: int | None = None, search: str | None = None,
                   item_id: int | None = None, date_from: date | None = None,
                   date_to: date | None = None, has_stock: bool = True) -> dict:
    """Posted inwards, OLDEST FIRST, each with what its lines can still give back.

    `has_stock` (the default) keeps only inwards with something of at least one line
    still on the shelf: an inward whose goods have all gone has nothing to correct, and
    listing it would bury the ones that do.
    """
    allowed = await warehouse_ids_for_user(db, user)
    stmt = select(m.Receipt).where(
        m.Receipt.is_stock_posted.is_(True),
        m.Receipt.status != ReceiptStatus.CANCELLED.value,
        m.Receipt.receipt_type.in_(CORRECTABLE_TYPES))
    if allowed is not None:
        stmt = stmt.where(m.Receipt.warehouse_id.in_(allowed or {0}))
    if warehouse_id:
        stmt = stmt.where(m.Receipt.warehouse_id == warehouse_id)
    if date_from:
        stmt = stmt.where(m.Receipt.grn_date >= date_from)
    if date_to:
        stmt = stmt.where(m.Receipt.grn_date <= date_to)
    if item_id:
        stmt = stmt.where(select(m.ReceiptItem.id).where(
            m.ReceiptItem.receipt_id == m.Receipt.id,
            m.ReceiptItem.item_id == item_id).exists())
    if search and search.strip():
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(
            m.Receipt.grn_no.ilike(like), m.Receipt.po_no.ilike(like),
            m.Receipt.vendor_name.ilike(like), m.Receipt.invoice_no.ilike(like),
            select(m.ReceiptItem.id).where(
                m.ReceiptItem.receipt_id == m.Receipt.id,
                or_(m.ReceiptItem.item_code.ilike(like),
                    m.ReceiptItem.item_name.ilike(like))).exists()))
    if has_stock:
        stmt = stmt.where(
            select(m.ReceiptItem.id)
            .join(Stock, and_(Stock.warehouse_id == m.Receipt.warehouse_id,
                              Stock.item_id == m.ReceiptItem.item_id,
                              Stock.batch_id == m.ReceiptItem.batch_id))
            .where(m.ReceiptItem.receipt_id == m.Receipt.id,
                   m.ReceiptItem.accepted_qty > 0, Stock.total_qty > 0).exists())
    # Oldest first — the order the stock came in. The id breaks a tie so a page never
    # repeats or skips a row between one request and the next.
    stmt = stmt.order_by(m.Receipt.grn_date.asc(), m.Receipt.id.asc())
    page = await paginate(db, stmt, params)

    receipts: list[m.Receipt] = page["items"]
    if not receipts:
        return page
    lines = await _lines_of(db, [r.id for r in receipts])
    by_receipt: dict[int, list[m.ReceiptItem]] = defaultdict(list)
    for line in lines:
        by_receipt[line.receipt_id].append(line)
    claims = await _open_claims(db, [line.id for line in lines])
    wh_of = {r.id: r.warehouse_id for r in receipts}
    pools = await _shelf_pools(db, [(wh_of[line.receipt_id], line) for line in lines])
    page["items"] = [
        _receipt_view(r, [
            _line_view(line, claims.get(line.id, ZERO), pools.of(r.warehouse_id, line))
            for line in by_receipt[r.id]])
        for r in receipts]
    return page


# --------------------------------------------------------------------------- #
#  The plan: the audit's lines for one inward
# --------------------------------------------------------------------------- #

async def _load_correctable(db: AsyncSession, receipt_id: int, user) -> m.Receipt:
    receipt = await db.get(m.Receipt, receipt_id)
    if receipt is None:
        raise NotFoundError(f"Inward {receipt_id} not found")
    allowed = await warehouse_ids_for_user(db, user)
    if allowed is not None and receipt.warehouse_id not in allowed:
        raise PermissionError_(f"{receipt.warehouse_name or 'This warehouse'} is outside the "
                               "stock you can see")
    _assert_correctable(receipt)
    return receipt


def _assert_correctable(receipt: m.Receipt) -> None:
    if receipt.status == ReceiptStatus.CANCELLED.value:
        raise ValidationError(f"{receipt.grn_no} is already cancelled.")
    if not receipt.is_stock_posted:
        raise ValidationError(
            f"{receipt.grn_no} has not reached stock yet. Cancel or edit the receipt itself — "
            "an inward correction is for stock that is already in the warehouse.")
    if receipt.receipt_type not in CORRECTABLE_TYPES:
        raise ValidationError(
            f"{receipt.grn_no} is a {receipt.receipt_type.lower()} receipt. Only a purchase or "
            "direct inward can be corrected here.")


async def plan(db: AsyncSession, receipt_id: int, user, mode: str) -> dict:
    """The lines of the audit that corrects one inward, ready for the audit form.

    `cancel` plans every line coming off in full, and refuses — saying which line and
    how much is left — if any of it has already gone. `adjust` lists the same lines with
    nothing taken yet, for the user to enter the true count against each.
    """
    if mode not in (MODE_CANCEL, MODE_ADJUST):
        raise ValidationError(f"mode must be {MODE_CANCEL!r} or {MODE_ADJUST!r}")
    receipt = await _load_correctable(db, receipt_id, user)
    lines = await _lines_of(db, [receipt.id])
    claims = await _open_claims(db, [line.id for line in lines])
    pools = await _shelf_pools(db, [(receipt.warehouse_id, line) for line in lines])
    views = {line.id: _line_view(line, claims.get(line.id, ZERO),
                                 pools.of(receipt.warehouse_id, line)) for line in lines}
    header = _receipt_view(receipt, list(views.values()))
    if mode == MODE_CANCEL and not header["can_cancel"]:
        raise ValidationError(f"{receipt.grn_no} cannot be cancelled in full. "
                              f"{header['cancel_blocked_reason']}")

    lots_by_item: dict[int, list[dict]] = {}
    out: list[dict] = []
    for line in lines:
        view = views[line.id]
        if view["accepted_qty"] <= 0:
            continue
        if line.item_id not in lots_by_item:
            lots_by_item[line.item_id] = await audit_writeoff.audit_lots(
                db, receipt.warehouse_id, line.item_id, user)
        combo = (int(line.brand_id or 0), int(line.variant_id or 0), int(line.model_id or 0))
        lots = [dict(lot) for lot in lots_by_item[line.item_id]
                if lot["batch_id"] == int(line.batch_id or 0)
                and (line.combination_any
                     or (lot["brand_id"], lot["variant_id"], lot["model_id"]) == combo)]
        want = _d(view["accepted_qty"]) if mode == MODE_CANCEL else ZERO
        for lot, qty in zip(lots, spread(want, lots, int(line.bin_id or 0))):
            lot["write_off"] = float(qty)
        out.append({
            **view,
            "item": {
                "item_id": line.item_id, "item_code": line.item_code,
                "item_name": line.item_name, "uom_code": line.uom_code,
                "system_qty": float(sum((_d(lot["system_qty"]) for lot in lots), ZERO)),
                "reserved_qty": float(sum((_d(lot["reserved_qty"]) for lot in lots), ZERO)),
                "tracking": lots[0]["tracking"] if lots else "NONE",
            },
            "lots": lots,
        })
    return {"receipt": {k: v for k, v in header.items() if k != "lines"},
            "mode": mode, "lines": out}


# --------------------------------------------------------------------------- #
#  The hooks inventory calls (rule 5: inventory cannot import this module)
# --------------------------------------------------------------------------- #

async def validate_source(db: AsyncSession, data, plans, user) -> str:
    """`inventory.hooks.ON_ADJUSTMENT_SOURCE`: refuse a correction that does not match its
    inward, and name the inward on the audit.

    Checked when the audit is RAISED, so a wrong one never reaches an approver. The audit's
    own check then holds each LOT to what the shelf has; this holds each LINE to what the
    inward booked in, less what other corrections are already waiting to take.
    """
    receipt = await db.get(m.Receipt, data.source_id)
    if receipt is None:
        raise NotFoundError(f"Inward {data.source_id} not found")
    _assert_correctable(receipt)
    if receipt.warehouse_id != data.warehouse_id:
        raise ValidationError(
            f"{receipt.grn_no} was received at {receipt.warehouse_name}; its correction must be "
            "raised there.")
    lines = {line.id: line for line in await _lines_of(db, [receipt.id])}
    claims = await _open_claims(db, list(lines))

    requested: dict[int, Decimal] = defaultdict(lambda: ZERO)
    for item_data, qty in plans:
        line = lines.get(int(item_data.source_line_id))
        if line is None:
            raise ValidationError(
                f"Line {item_data.source_line_id} is not a line of {receipt.grn_no}.")
        if line.item_id != item_data.item_id:
            raise ValidationError(
                f"{line.item_code}: this audit line is for a different item than the inward line "
                "it says it corrects.")
        if int(line.batch_id or 0) and int(item_data.batch_id or 0) != int(line.batch_id):
            raise ValidationError(
                f"{line.item_code}: the inward booked batch {line.batch_no or line.batch_id}; "
                "a correction takes stock off that batch only.")
        requested[line.id] += _d(qty)

    for line_id, qty in requested.items():
        line = lines[line_id]
        room = _d(line.accepted_qty) - claims.get(line_id, ZERO)
        if qty > room:
            waiting = claims.get(line_id, ZERO)
            raise ValidationError(
                f"{line.item_code}: {receipt.grn_no} still carries {_fmt(_d(line.accepted_qty))}"
                + (f", of which {_fmt(waiting)} is already waiting to be corrected" if waiting else "")
                + f". It cannot give back {_fmt(qty)}.")
    return receipt.grn_no


async def apply_on_post(db: AsyncSession, adjustment, adj_item, user) -> None:
    """`inventory.hooks.ON_ADJUSTMENT_OUT`: when a correction posts, the inward follows
    its stock — INSIDE the posting transaction, so the stock and the document move
    together or not at all.

    * the line's `received_qty` and `accepted_qty` fall by what was taken, and
      `corrected_qty` records it, so the original is never lost;
    * the receipt's totals are recomputed;
    * if no line is left carrying anything, the receipt is CANCELLED — the "cancel the
      whole inward" case;
    * the purchase order is re-derived from the receipts (`_sync_po_receipt_status`), so
      the quantity is OWED AGAIN and the order is open for a correct re-inward.
    """
    if adjustment.reason != REASON or not adj_item.source_line_id:
        return
    qty = _d(adj_item.quantity)
    if qty <= ZERO:
        return
    from app.modules.warehouse import service  # late: service registers these hooks

    line = (await db.execute(
        select(m.ReceiptItem).where(m.ReceiptItem.id == adj_item.source_line_id)
        .with_for_update())).scalar_one_or_none()
    if line is None:
        raise ValidationError(
            f"{adjustment.adjustment_no}: the inward line it corrects no longer exists.")
    receipt = (await db.execute(
        select(m.Receipt).where(m.Receipt.id == line.receipt_id).with_for_update())).scalar_one()
    if receipt.status == ReceiptStatus.CANCELLED.value:
        raise ValidationError(
            f"{receipt.grn_no} was cancelled after this correction was raised.")
    old_accepted = _d(line.accepted_qty)
    if qty > old_accepted:
        raise ValidationError(
            f"{receipt.grn_no} now carries only {_fmt(old_accepted)} of {line.item_code}; "
            f"it cannot give back {_fmt(qty)}. Reject this correction and raise it again.")
    before = {"status": receipt.status, "accepted": str(old_accepted),
              "received": str(_d(line.received_qty))}

    new_accepted = old_accepted - qty
    line.accepted_qty = new_accepted
    line.received_qty = max(ZERO, _d(line.received_qty) - qty)
    line.corrected_qty = _d(line.corrected_qty) + qty
    if old_accepted > ZERO and line.amount is not None:
        # Keep whatever the line's amount formula was: scale it with the quantity.
        line.amount = (_d(line.amount) * new_accepted / old_accepted).quantize(Decimal("0.01"))
    # The codes this correction retired are no longer on the inward.
    gone = {str(c).strip() for c in (adj_item.serial_numbers or []) if str(c).strip()}
    if gone:
        line.serial_numbers = [c for c in (line.serial_numbers or []) if str(c) not in gone] or None
        line.imei_numbers = [c for c in (line.imei_numbers or []) if str(c) not in gone] or None
    await db.flush()

    all_lines = await _lines_of(db, [receipt.id])
    receipt.total_items = len(all_lines)
    receipt.total_received_qty = sum((_d(x.received_qty) for x in all_lines), ZERO)
    receipt.total_accepted_qty = sum((_d(x.accepted_qty) for x in all_lines), ZERO)
    receipt.total_rejected_qty = sum((_d(x.rejected_qty) for x in all_lines), ZERO)
    receipt.total_value = sum((_d(x.amount) for x in all_lines), ZERO)
    if all(_d(x.accepted_qty) == ZERO for x in all_lines):
        receipt.status = ReceiptStatus.CANCELLED.value
        receipt.remarks = (f"{receipt.remarks or ''}\nCancelled by inward correction "
                           f"{adjustment.adjustment_no}").strip()
    await db.flush()
    await service._sync_po_receipt_status(db, receipt.po_id)

    await write_audit(
        db, entity="inb_receipts", entity_id=receipt.id, entity_no=receipt.grn_no,
        action=AuditAction.UPDATE, actor=user, before=before,
        after={"status": receipt.status, "accepted": str(new_accepted),
               "received": str(_d(line.received_qty)), "corrected": str(_d(line.corrected_qty)),
               "adjustment": adjustment.adjustment_no},
        summary=(f"{receipt.grn_no} corrected by {adjustment.adjustment_no}: "
                 f"{_fmt(qty)} of {line.item_code} taken back off the inward"),
    )
