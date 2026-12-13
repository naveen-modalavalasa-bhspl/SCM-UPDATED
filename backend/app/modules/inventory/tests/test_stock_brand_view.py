"""Stock Balance and Stock Ledger, read by brand (2026-12-13).

One lot — mouse, batch B-11, Rack R1 Shelf 2 — holds 6 Logitech and 4 Dell. It is two
`stk_balance` rows (the brand is part of the key) and always was; the screens could
not say which was which. Now the lot rows carry their brand, a Brand view groups by
it, and every stock screen filters by item and brand.
"""
import pytest

from app.modules.inventory import service
from app.modules.inventory.models import Stock
from app.shared.models.master import Brand, Item
from app.shared.models.warehouse import Warehouse
from app.core.pagination import PageParams

pytestmark = pytest.mark.asyncio


async def _shelf(db):
    """Put the lot on the shelf the one legal way — `move_stock` — so the ledger rows
    are the real ones, each carrying the brand that moved."""
    from types import SimpleNamespace
    store = Warehouse(code="WH-B", name="Central WH", warehouse_type="MAIN",
                      is_bin_managed=False, is_active=True)
    mouse = Item(code="ITM-GEN-0011", name="USB mouse", uom_code="NOS", is_active=True)
    logitech = Brand(code="LOGI", name="Logitech", is_active=True)
    dell = Brand(code="DELL", name="Dell", is_active=True)
    db.add_all([store, mouse, logitech, dell])
    await db.flush()
    clerk = SimpleNamespace(id=7, full_name="Store Clerk")
    for brand_id, qty in ((logitech.id, 6), (dell.id, 4), (0, 2)):
        await service.move_stock(db, mouse.id, qty, "IN", "OPENING", 1, "GRN-31", clerk,
                                 warehouse_id=store.id, batch_id=11, brand_id=brand_id)
    await service.move_stock(db, mouse.id, 1, "OUT", "OPENING", 2, "WHI0040", clerk,
                             warehouse_id=store.id, batch_id=11, brand_id=dell.id)
    await db.commit()
    return store, mouse, logitech, dell


def _page():
    return PageParams(page=1, size=50)


async def test_the_lot_rows_say_which_brand_they_are(db):
    store, mouse, logitech, dell = await _shelf(db)

    page = await service.list_stock(db, _page(), item_id=mouse.id, stock_view="all")

    assert sorted((r.brand_name or "", float(r.total_qty)) for r in page["items"]) == [
        ("", 2.0), ("Dell", 3.0), ("Logitech", 6.0)]


async def test_the_brand_view_adds_up_to_the_item_overview(db):
    store, mouse, logitech, dell = await _shelf(db)

    overview = await service.list_stock_grouped(db, _page(), item_id=mouse.id)
    by_brand = await service.list_stock_grouped(db, _page(), item_id=mouse.id, by_brand=True)

    [item_row] = overview["items"]
    assert item_row["total_qty"] == 11.0
    assert item_row["brand_count"] == 3
    rows = {(r["brand_name"], r["total_qty"]) for r in by_brand["items"]}
    assert rows == {("Logitech", 6.0), ("Dell", 3.0), ("No brand", 2.0)}
    assert sum(r["total_qty"] for r in by_brand["items"]) == item_row["total_qty"]


async def test_the_brand_filter_narrows_every_reading_the_same_way(db):
    store, mouse, logitech, dell = await _shelf(db)
    only_dell = str(dell.id)

    lots = await service.list_stock(db, _page(), item_id=mouse.id, stock_view="all",
                                    brand_ids=only_dell)
    grouped = await service.list_stock_grouped(db, _page(), item_id=mouse.id,
                                               brand_ids=only_dell)
    tiles = await service.stock_summary(db, item_id=mouse.id, stock_view="all",
                                        brand_ids=only_dell)

    assert [float(r.total_qty) for r in lots["items"]] == [3.0]
    assert [r["total_qty"] for r in grouped["items"]] == [3.0]
    assert tiles["total_qty"] == 3.0


async def test_no_brand_is_a_brand_you_can_filter_to(db):
    store, mouse, logitech, dell = await _shelf(db)

    lots = await service.list_stock(db, _page(), item_id=mouse.id, stock_view="all",
                                    brand_ids="0")

    assert [float(r.total_qty) for r in lots["items"]] == [2.0]


async def test_the_ledger_says_which_brand_moved_and_filters_by_it(db):
    store, mouse, logitech, dell = await _shelf(db)

    every = await service.list_movements(db, _page(), item_id=mouse.id)
    dell_only = await service.list_movements(db, _page(), item_id=mouse.id,
                                             brand_ids=str(dell.id))
    dell_totals = await service.movement_summary(db, item_id=mouse.id,
                                                 brand_ids=str(dell.id))

    assert sorted((r.brand_name or "No brand", r.direction, float(r.quantity))
                  for r in every["items"]) == [
        ("Dell", "IN", 4.0), ("Dell", "OUT", 1.0), ("Logitech", "IN", 6.0),
        ("No brand", "IN", 2.0)]
    assert [(r.direction, float(r.quantity)) for r in dell_only["items"]] == [
        ("OUT", 1.0), ("IN", 4.0)]
    assert dell_totals == {"movements": 2, "total_in": 4.0, "total_out": 1.0}


def test_a_stray_comma_narrows_nothing_by_accident():
    assert service.brand_filter("9, ,0,") == [9, 0]
    assert service.brand_filter("") is None
    assert service.brand_filter(",,") is None
