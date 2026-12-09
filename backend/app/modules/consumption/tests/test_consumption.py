"""Recording consumption against the stock a user holds (2026-12-07).

Each test starts from one point holding 10 units of one item and pins one rule:

- saving takes the quantity off the shelf and writes the ledger under the right head;
- asking for more than the shelf holds is refused and takes nothing;
- stock at a point the user does not hold cannot be recorded against;
- a reversal puts the stock back exactly, and only once;
- a serial-tracked item is refused.

`held_points` is patched: which points a login holds is the HCM mirror's business and has
its own tests; here it is an input.
"""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.exceptions import PermissionError_, ValidationError
from app.core.pagination import PageParams
from app.modules.consumption import service
from app.modules.consumption.schemas import ConsumptionIn, ConsumptionLineIn
from app.modules.inventory import service as inv
from app.modules.inventory.models import Stock, StockMovement
from app.shared.models.master import Item
from app.shared.models.warehouse import Warehouse

pytestmark = pytest.mark.asyncio


async def _shelf(db, make_user, monkeypatch, *, held=True, serial=False):
    user = await make_user(employee_id=801, username="lip_keeper",
                           permissions=["consumption.view", "consumption.create",
                                        "consumption.reverse"])
    wh = Warehouse(code="LIP-C1", name="LIP Consumer", warehouse_type="LIP",
                   is_bin_managed=False, is_active=True)
    item = Item(code="GLV-1", name="Gloves", uom_code="PKT", is_active=True,
                is_serial_tracked=serial)
    db.add_all([wh, item])
    await db.commit()
    await inv.move_stock(db, item_id=item.id, qty=10, direction="IN", ref_type="GRN",
                         ref_id=1, ref_no="GRN-C-1", user=user, warehouse_id=wh.id)
    await db.commit()

    held_id = wh.id                      # read once: a rollback expires `wh`

    async def _held(_db, _user):
        return {held_id} if held else set()
    monkeypatch.setattr(service, "held_points", _held)
    return user, wh, item


def _entry(wh, item, qty, **kw):
    return ConsumptionIn(warehouse_id=wh.id, items=[
        ConsumptionLineIn(item_id=item.id, quantity=Decimal(str(qty)))], **kw)


async def _free_ids(db, warehouse_id, item_id) -> Decimal:
    return Decimal(str(await db.scalar(
        select(func.coalesce(func.sum(Stock.available_qty), 0)).where(
            Stock.warehouse_id == warehouse_id, Stock.item_id == item_id))))


async def _free(db, wh, item) -> Decimal:
    return await _free_ids(db, wh.id, item.id)


async def test_saving_takes_the_stock_off_and_writes_the_ledger(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch)
    doc = await service.create(db, _entry(wh, item, 4), user)
    assert doc.status == "POSTED" and doc.total_qty == Decimal("4")
    assert await _free(db, wh, item) == Decimal("6")
    ref = (await db.execute(select(StockMovement.ref_type, StockMovement.direction)
                            .where(StockMovement.ref_no == doc.consumption_no))).all()
    assert ref == [("CONSUMPTION", "OUT")]


async def test_wastage_posts_under_its_own_head_and_needs_a_reason(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch)
    with pytest.raises(ValidationError):
        await service.create(db, _entry(wh, item, 1, entry_type="WASTAGE"), user)
    doc = await service.create(
        db, _entry(wh, item, 1, entry_type="WASTAGE", reason="DAMAGED"), user)
    head = await db.scalar(select(StockMovement.ref_type)
                           .where(StockMovement.ref_no == doc.consumption_no))
    assert head == "WASTAGE"


async def test_more_than_the_shelf_holds_is_refused_and_takes_nothing(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch)
    wh_id, item_id = wh.id, item.id           # a rollback expires the ORM objects
    with pytest.raises(ValidationError) as err:
        await service.create(db, _entry(wh, item, 11), user)
    assert "GLV-1" in err.value.message          # the message names the item
    await db.rollback()
    await db.refresh(user)                      # expired by the rollback too
    assert await _free_ids(db, wh_id, item_id) == Decimal("10")
    assert (await service.list_entries(db, PageParams(page=1, size=20), user))["total"] == 0


async def test_a_point_the_user_does_not_hold_is_refused(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch, held=False)
    with pytest.raises(PermissionError_):
        await service.create(db, _entry(wh, item, 1), user)
    assert await _free(db, wh, item) == Decimal("10")


async def test_my_stock_lists_only_the_held_points(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch)
    page = await service.my_stock(db, PageParams(page=1, size=20), user)
    assert [r["item_code"] for r in page["items"]] == ["GLV-1"]
    assert page["items"][0]["available_qty"] == Decimal("10")
    other = Warehouse(code="LIP-C2", name="Elsewhere", warehouse_type="LIP",
                      is_bin_managed=False, is_active=True)
    db.add(other)
    await db.commit()
    await inv.move_stock(db, item_id=item.id, qty=5, direction="IN", ref_type="GRN",
                         ref_id=2, ref_no="GRN-C-2", user=user, warehouse_id=other.id)
    await db.commit()
    page = await service.my_stock(db, PageParams(page=1, size=20), user)
    assert page["total"] == 1                       # still only the point it holds


async def test_a_reversal_puts_the_stock_back_once(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch)
    doc = await service.create(db, _entry(wh, item, 4), user)
    back = await service.reverse(db, doc.id, "Counted the wrong shelf", user)
    assert back.status == "REVERSED" and back.can_reverse is False
    assert await _free(db, wh, item) == Decimal("10")
    with pytest.raises(ValidationError):
        await service.reverse(db, doc.id, "Again", user)
    assert await _free(db, wh, item) == Decimal("10")


async def test_a_serial_tracked_item_is_refused(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch, serial=True)
    with pytest.raises(ValidationError):
        await service.create(db, _entry(wh, item, 1), user)
    page = await service.my_stock(db, PageParams(page=1, size=20), user)
    assert page["items"][0]["recordable"] is False


async def test_the_future_is_refused(db, make_user, monkeypatch):
    user, wh, item = await _shelf(db, make_user, monkeypatch)
    with pytest.raises(ValidationError):
        await service.create(
            db, _entry(wh, item, 1, consumed_on=date(2099, 1, 1)), user)
