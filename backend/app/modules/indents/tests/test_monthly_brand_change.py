"""A monthly cycle may give another brand than its indents asked for (2026-12-13).

The single-indent allocation screen could always do this: pick Dell under "Other
brands in stock", say why, and the allocation records the change. The monthly cycle
screen added every brand together, sent no brand, and the save held each line to the
brand it asked for — 0 Logitech free, refused, while 30 Dell sat on the shelf.
"""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.modules.indents import service
from app.modules.indents.models import Indent, IndentItem
from app.modules.inventory.schemas import AllocationBatchIn
from app.modules.inventory import service as inventory_service
from app.modules.inventory.models import AllocationItem, Stock
from app.modules.indents.enums import IndentType
from app.shared.enums import IndentStatus
from app.shared.models.master import Brand, BrandItemMapping, Item, Uom
from app.shared.models.warehouse import Warehouse

pytestmark = pytest.mark.asyncio


async def _cycle(db, make_user, monkeypatch):
    """August: two lab indents ask for 20 Logitech mice; the store holds 30 Dell."""
    monkeypatch.setattr(inventory_service, "warehouse_ids_for_user",
                        _every_point, raising=True)
    user = await make_user(employee_id=41, username="desk", full_name="Desk Store",
                           permissions=["allocation.change_brand"])
    uom = Uom(code="NOS", name="Numbers")
    db.add(uom)
    await db.flush()
    mouse = Item(code="ITM-GEN-0042", name="USB mouse", uom_id=uom.id, uom_code="NOS",
                 is_active=True)
    logitech = Brand(code="LOGI", name="Logitech", is_active=True)
    dell = Brand(code="DELL", name="Dell", is_active=True)
    store = Warehouse(code="WH-M", name="Central WH", warehouse_type="MAIN",
                      is_bin_managed=False, is_active=True)
    db.add_all([mouse, logitech, dell, store])
    await db.flush()
    db.add_all([BrandItemMapping(item_id=mouse.id, brand_id=b.id, is_active=True)
                for b in (logitech, dell)])
    db.add(Stock(warehouse_id=store.id, warehouse_name=store.name, item_id=mouse.id,
                 item_code=mouse.code, item_name=mouse.name, uom_code="NOS",
                 brand_id=dell.id, total_qty=Decimal("30"), available_qty=Decimal("30"),
                 reserved_qty=Decimal("0")))
    indents = []
    for n, qty in ((1, 14), (2, 6)):
        indent = Indent(indent_no=f"IND-M-{n}", indent_date=date(2026, 8, 3),
                        indent_type=IndentType.MONTHLY.value,
                        requested_by_id=user.id, requested_by_name=user.full_name,
                        status=IndentStatus.AWAITING_ALLOCATION.value,
                        total_items=1, total_qty=Decimal(qty))
        db.add(indent)
        await db.flush()
        db.add(IndentItem(indent_id=indent.id, line_no=1, item_id=mouse.id,
                          item_code=mouse.code, item_name=mouse.name, uom_code="NOS",
                          quantity=Decimal(qty), approved_quantity=Decimal(qty),
                          brand_id=logitech.id, brand_name="Logitech"))
        indents.append(indent)
    await db.commit()
    return user, mouse, logitech, dell, store, indents


async def _every_point(db, user):
    return None


async def test_the_cycle_shows_what_was_asked_and_each_brand_on_the_shelf(
        db, make_user, monkeypatch):
    user, mouse, logitech, dell, store, _ = await _cycle(db, make_user, monkeypatch)

    demand = await service.fulfilment_batch(db, user, indent_type=IndentType.MONTHLY.value)

    row = next(r for r in demand["items"] if r["item_id"] == mouse.id)
    assert {line["brand_name"] for line in row["demand"]} == {"Logitech"}
    shelf = next(w for w in row["warehouses"] if w["warehouse_id"] == store.id)
    assert shelf["combinations"] == [{
        "brand_id": dell.id, "variant_id": 0, "model_id": 0, "available_qty": 30.0,
        "brand_name": "Dell", "variant_name": None, "model_name": None}]


async def test_a_cycle_gives_dell_where_logitech_is_out_and_records_why(
        db, make_user, monkeypatch):
    user, mouse, logitech, dell, store, indents = await _cycle(db, make_user, monkeypatch)
    lines = {i.id: (await db.execute(select(IndentItem).where(
        IndentItem.indent_id == i.id))).scalar_one() for i in indents}

    body = AllocationBatchIn(allocations=[{
        "indent_id": indent.id,
        "decisions": [{
            "indent_item_id": lines[indent.id].id, "item_id": mouse.id,
            "requested_qty": float(lines[indent.id].quantity),
            "quantity": float(lines[indent.id].quantity), "warehouse_id": store.id,
            "brand_id": dell.id, "substitution_reason": "Logitech out of stock, same spec",
        }],
    } for indent in indents])
    result = await service.decide_allocations_batch(db, body, user)

    assert result["created_count"] == 2, result
    await db.commit()
    given = (await db.execute(select(AllocationItem).where(
        AllocationItem.item_id == mouse.id))).scalars().all()
    assert {row.brand_id for row in given} == {dell.id}
    assert {row.substituted_from for row in given} == {"Logitech"}
    assert {row.substitution_reason for row in given} == {"Logitech out of stock, same spec"}
    assert sum(row.quantity for row in given) == Decimal("20")


async def test_without_a_brand_the_cycle_still_holds_each_line_to_what_it_asked(
        db, make_user, monkeypatch):
    """Unchanged behaviour when the desk picks nothing: Logitech asked, none free —
    refused, and the refusal now has an answer on screen (pick Dell)."""
    user, mouse, logitech, dell, store, indents = await _cycle(db, make_user, monkeypatch)
    line = (await db.execute(select(IndentItem).where(
        IndentItem.indent_id == indents[0].id))).scalar_one()

    body = AllocationBatchIn(allocations=[{
        "indent_id": indents[0].id,
        "decisions": [{"indent_item_id": line.id, "item_id": mouse.id,
                       "requested_qty": 14, "quantity": 14, "warehouse_id": store.id}],
    }])
    result = await service.decide_allocations_batch(db, body, user)

    assert result["created_count"] == 0
    assert "only 0 is free" in result["failed"][0]["reason"]


async def test_without_the_permission_the_cycle_may_not_give_another_brand(
        db, make_user, monkeypatch):
    """The brand change is a permission per document (2026-12-13): a desk whose role
    lacks `allocation.change_brand` is told so, and nothing is allocated."""
    _, mouse, logitech, dell, store, indents = await _cycle(db, make_user, monkeypatch)
    junior = await make_user(employee_id=42, username="junior", full_name="Junior Desk")
    for indent in indents:
        indent.requested_by_id = junior.id
    await db.commit()
    line = (await db.execute(select(IndentItem).where(
        IndentItem.indent_id == indents[0].id))).scalar_one()

    body = AllocationBatchIn(allocations=[{
        "indent_id": indents[0].id,
        "decisions": [{"indent_item_id": line.id, "item_id": mouse.id,
                       "requested_qty": 14, "quantity": 14, "warehouse_id": store.id,
                       "brand_id": dell.id}],
    }])
    result = await service.decide_allocations_batch(db, body, junior)

    assert result["created_count"] == 0
    reason = result["failed"][0]["reason"]
    assert "you may not give another brand when allocating" in reason
    assert "Logitech → Dell" in reason
