"""An inward that booked in more than was there is corrected from the inward (2026-12-02).

An inward correction is a stock audit (reason INWARD_CORRECTION) that names the goods
receipt it corrects. Each test starts from one posted receipt of 100 units with all 100
on the shelf, and pins one rule:

- raising it takes nothing yet, but CLAIMS the quantity on the line, so a second
  correction cannot be offered what the first is already waiting to take;
- approving it takes the stock off AND lowers the receipt line, the receipt's totals;
- a correction that empties every line cancels the inward;
- stock that has already been issued is not the inward's to give back;
- the worklist lists the oldest inward first.
"""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.exceptions import ValidationError
from app.core.pagination import PageParams
from app.modules.inventory import service as inv
from app.modules.inventory.models import Stock
from app.modules.inventory.schemas import AdjustmentIn, AdjustmentItemIn
from app.modules.warehouse import inward_correction as ic
from app.modules.warehouse import models as m
from app.modules.warehouse import service as _registers_hooks  # noqa: F401
from app.shared.models.master import Item
from app.shared.models.warehouse import Warehouse

pytestmark = pytest.mark.asyncio


async def _store(db, make_user):
    raiser = await make_user(employee_id=501, username="store_keeper",
                             permissions=["stock.view", "stock.adjust"])
    approver = await make_user(employee_id=502, username="store_lead",
                               permissions=["stock.view", "stock.adjust.approve"])
    wh = Warehouse(code="WH-IC", name="Inward store", warehouse_type="MAIN",
                   is_bin_managed=False, is_active=True)
    item = Item(code="CBL-1", name="Patch cable", uom_code="NOS", is_active=True)
    db.add_all([wh, item])
    await db.commit()
    return raiser, approver, wh, item


async def _inward(db, user, wh, item, *, grn_no="GRN-IC-1", qty=100, day=date(2026, 11, 1),
                  put_on_shelf=True):
    """A posted purchase receipt of `qty` units, with that many on the shelf."""
    if put_on_shelf:
        await inv.move_stock(db, item_id=item.id, qty=qty, direction="IN", ref_type="GRN",
                             ref_id=1, ref_no=grn_no, user=user, warehouse_id=wh.id)
    receipt = m.Receipt(
        grn_no=grn_no, receipt_type="PURCHASE", grn_date=day, warehouse_id=wh.id,
        warehouse_name=wh.name, status="COMPLETED", is_stock_posted=True, total_items=1,
        total_received_qty=qty, total_accepted_qty=qty, total_value=qty * 10)
    db.add(receipt)
    await db.flush()
    line = m.ReceiptItem(
        receipt_id=receipt.id, line_no=1, item_id=item.id, item_code=item.code,
        item_name=item.name, uom_code=item.uom_code, ordered_qty=qty, received_qty=qty,
        accepted_qty=qty, rate=10, amount=qty * 10, batch_id=0, bin_id=0)
    db.add(line)
    await db.commit()
    return receipt, line


def _correction(wh, receipt, line, item, *, physical):
    return AdjustmentIn(
        warehouse_id=wh.id, reason="INWARD_CORRECTION", source_type="RECEIPT",
        source_id=receipt.id, remarks="booked in too many",
        items=[AdjustmentItemIn(item_id=item.id, physical_qty=physical,
                                source_line_id=line.id)])


async def _on_shelf(db, item):
    return Decimal(str(await db.scalar(
        select(func.coalesce(func.sum(Stock.total_qty), 0)).where(Stock.item_id == item.id))))


async def _fresh(db, row):
    await db.refresh(row)
    return row


async def test_raising_a_correction_claims_the_quantity_but_takes_no_stock(db, make_user):
    raiser, _, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)

    audit = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=80), raiser)

    assert audit.status == "PENDING_APPROVAL"
    assert audit.reason == "INWARD_CORRECTION"
    assert (audit.source_type, audit.source_id, audit.source_no) == (
        "RECEIPT", receipt.id, "GRN-IC-1")
    assert audit.items[0].source_line_id == line.id
    assert await _on_shelf(db, item) == Decimal(100)      # nothing has left yet
    assert Decimal(str((await _fresh(db, line)).accepted_qty)) == Decimal(100)

    page = await ic.worklist(db, PageParams(page=1, size=20), raiser)
    view = page["items"][0]["lines"][0]
    assert (view["accepted_qty"], view["pending_qty"], view["adjustable_qty"]) == (100, 20, 80)


async def test_approving_it_takes_the_stock_off_and_lowers_the_inward(db, make_user):
    raiser, approver, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)
    audit = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=80), raiser)

    await inv.act_on_adjustment(db, audit.id, "APPROVE", approver)

    assert await _on_shelf(db, item) == Decimal(80)
    line, receipt = await _fresh(db, line), await _fresh(db, receipt)
    assert Decimal(str(line.accepted_qty)) == Decimal(80)
    assert Decimal(str(line.received_qty)) == Decimal(80)
    assert Decimal(str(line.corrected_qty)) == Decimal(20)          # the original is kept
    assert Decimal(str(line.amount)) == Decimal("800.00")           # scaled with the quantity
    assert Decimal(str(receipt.total_accepted_qty)) == Decimal(80)
    assert receipt.status == "COMPLETED"                            # part-corrected, still posted


async def test_a_second_correction_cannot_claim_what_the_first_is_waiting_to_take(
        db, make_user):
    raiser, _, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)
    await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=30), raiser)      # claims 70

    with pytest.raises(ValidationError, match="already waiting"):
        await inv.create_stock_adjustment(
            db, _correction(wh, receipt, line, item, physical=60), raiser)  # wants 40 more


async def test_rejecting_a_correction_releases_its_claim(db, make_user):
    raiser, approver, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)
    first = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=30), raiser)
    await inv.act_on_adjustment(db, first.id, "REJECT", approver, remarks="count again")

    again = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=30), raiser)
    assert again.status == "PENDING_APPROVAL"


async def test_correcting_every_line_to_nothing_cancels_the_inward(db, make_user):
    raiser, approver, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)

    plan = await ic.plan(db, receipt.id, raiser, "cancel")
    assert plan["lines"][0]["lots"][0]["write_off"] == 100

    audit = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=0), raiser)
    await inv.act_on_adjustment(db, audit.id, "APPROVE", approver)

    assert await _on_shelf(db, item) == Decimal(0)
    receipt = await _fresh(db, receipt)
    assert receipt.status == "CANCELLED"
    assert Decimal(str(receipt.total_accepted_qty)) == Decimal(0)
    assert "Cancelled by inward correction" in (receipt.remarks or "")
    # and it leaves the worklist: nothing of it is left to correct
    page = await ic.worklist(db, PageParams(page=1, size=20), raiser)
    assert page["items"] == []


async def test_stock_already_issued_is_not_the_inwards_to_give_back(db, make_user):
    raiser, approver, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)
    await inv.move_stock_out(db, item_id=item.id, qty=70, ref_type="ISSUE", ref_id=9,
                             ref_no="ISS-1", user=raiser, warehouse_id=wh.id)

    with pytest.raises(ValidationError, match="only 30 of 100"):
        await ic.plan(db, receipt.id, raiser, "cancel")           # cannot cancel in full

    plan = await ic.plan(db, receipt.id, raiser, "adjust")         # but 30 can still be adjusted
    assert plan["lines"][0]["adjustable_qty"] == 30
    assert plan["lines"][0]["issued_or_moved_qty"] == 70

    # Counting the shelf at zero takes the 30 that are left, and no more than the shelf
    # holds. The 70 that were issued stay accounted for: the inward ends carrying 70.
    audit = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=0), raiser)
    await inv.act_on_adjustment(db, audit.id, "APPROVE", approver)
    assert await _on_shelf(db, item) == Decimal(0)
    line, receipt = await _fresh(db, line), await _fresh(db, receipt)
    assert Decimal(str(line.accepted_qty)) == Decimal(70)
    assert Decimal(str(line.corrected_qty)) == Decimal(30)
    assert receipt.status == "COMPLETED"       # 70 of it is still on the books, issued


async def test_the_worklist_is_oldest_inward_first(db, make_user):
    raiser, _, wh, item = await _store(db, make_user)
    await _inward(db, raiser, wh, item, grn_no="GRN-NEW", qty=10, day=date(2026, 11, 20))
    await _inward(db, raiser, wh, item, grn_no="GRN-OLD", qty=10, day=date(2026, 10, 2))
    await _inward(db, raiser, wh, item, grn_no="GRN-MID", qty=10, day=date(2026, 11, 5))

    page = await ic.worklist(db, PageParams(page=1, size=20), raiser)

    assert [r["grn_no"] for r in page["items"]] == ["GRN-OLD", "GRN-MID", "GRN-NEW"]


async def test_only_an_inward_correction_may_name_a_source(db, make_user):
    raiser, _, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)
    bad = AdjustmentIn(warehouse_id=wh.id, reason="DAMAGE", source_type="RECEIPT",
                       source_id=receipt.id,
                       items=[AdjustmentItemIn(item_id=item.id, physical_qty=90)])
    with pytest.raises(ValidationError, match="Only an inward correction"):
        await inv.create_stock_adjustment(db, bad, raiser)


async def test_a_correction_must_say_which_line_it_corrects(db, make_user):
    raiser, _, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)
    bad = AdjustmentIn(warehouse_id=wh.id, reason="INWARD_CORRECTION", source_type="RECEIPT",
                       source_id=receipt.id,
                       items=[AdjustmentItemIn(item_id=item.id, physical_qty=90)])
    with pytest.raises(ValidationError, match="name the line"):
        await inv.create_stock_adjustment(db, bad, raiser)


async def test_an_inward_that_has_not_reached_stock_is_not_corrected_here(db, make_user):
    raiser, _, wh, item = await _store(db, make_user)
    receipt, line = await _inward(db, raiser, wh, item)
    receipt.is_stock_posted = False
    await db.commit()

    with pytest.raises(ValidationError, match="has not reached stock"):
        await ic.plan(db, receipt.id, raiser, "adjust")


# --- the purchase order is owed the difference again -----------------------------------

async def _ordered(db, raiser, wh, item, *, qty=100):
    """An accepted order for `qty`, received in full by one posted inward."""
    from app.modules.procurement.models import POItem, PurchaseOrder
    from app.shared.enums import POStatus, POVendorStatus
    from app.shared.models.master import Vendor

    vendor = Vendor(code="V-IC", name="Acme Traders", is_active=True)
    db.add(vendor)
    await db.flush()
    po = PurchaseOrder(po_no="PO-IC-1", vendor_id=vendor.id, vendor_name=vendor.name,
                       status=POStatus.ACCEPTED_BY_SUPPLIER.value, facility_id=wh.id,
                       vendor_status=POVendorStatus.ACCEPTED.value)
    db.add(po)
    await db.flush()
    po_line = POItem(po_id=po.id, item_id=item.id, item_code=item.code, quantity=qty,
                     rate=10, amount=qty * 10)
    db.add(po_line)
    await db.flush()
    receipt, line = await _inward(db, raiser, wh, item, qty=qty)
    receipt.po_id, receipt.po_no, line.po_item_id = po.id, po.po_no, po_line.id
    await db.commit()
    await _registers_hooks._sync_po_receipt_status(db, po.id)   # what posting did
    await db.commit()
    return po, po_line, receipt, line


async def test_a_partly_corrected_inward_leaves_the_order_owed_the_difference(db, make_user):
    raiser, approver, wh, item = await _store(db, make_user)
    po, po_line, receipt, line = await _ordered(db, raiser, wh, item)
    assert (await _fresh(db, po)).status == "RECEIVED"

    audit = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=70), raiser)
    await inv.act_on_adjustment(db, audit.id, "APPROVE", approver)

    po, po_line = await _fresh(db, po), await _fresh(db, po_line)
    assert Decimal(str(po_line.received_quantity)) == Decimal(70)
    assert po.status == "PARTIALLY_RECEIVED"              # 30 are owed again
    received = await _registers_hooks.po_received_by_line(db, po.id)
    assert received[po_line.id] == Decimal(70)             # the guard and the prefill agree


async def test_cancelling_the_whole_inward_gives_the_whole_order_back(db, make_user):
    raiser, approver, wh, item = await _store(db, make_user)
    po, po_line, receipt, line = await _ordered(db, raiser, wh, item)

    audit = await inv.create_stock_adjustment(
        db, _correction(wh, receipt, line, item, physical=0), raiser)
    await inv.act_on_adjustment(db, audit.id, "APPROVE", approver)

    assert (await _fresh(db, receipt)).status == "CANCELLED"
    po, po_line = await _fresh(db, po), await _fresh(db, po_line)
    assert Decimal(str(po_line.received_quantity)) == Decimal(0)
    assert po.status == "ACCEPTED_BY_SUPPLIER"             # nothing has arrived against it
    assert await _registers_hooks.po_received_by_line(db, po.id) == {}   # open for a re-inward
