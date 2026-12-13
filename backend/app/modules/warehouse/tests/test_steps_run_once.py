"""Every stock step happens once, even when pressed twice at the same moment
(2026-12-13, `platform/settings/run_once.py` + `press_once.py`).

Each test fires the SAME step twice concurrently — two requests, two database
connections, `asyncio.gather` — which is what two storekeepers, a double-click or a
browser retry produce. Before the fix both read "pending" and both did the work.
"""
import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.modules.inventory.models import Stock, StockMovement
from app.modules.warehouse.enums import (
    INSPECTION_EXECUTE, INSPECTION_VIEW, PUTAWAY_EXECUTE, PUTAWAY_VIEW, RECEIPT_CREATE,
    RECEIPT_VIEW,
)
from app.modules.warehouse.models import PutawayTask
from app.platform.settings.models import PressRecord
from app.shared.models.master import Item
from app.shared.models.warehouse import Bin, Warehouse

pytestmark = pytest.mark.asyncio

STORE = [RECEIPT_CREATE, RECEIPT_VIEW, INSPECTION_VIEW, INSPECTION_EXECUTE,
         PUTAWAY_VIEW, PUTAWAY_EXECUTE, "stock.view"]


async def _store(db, *, bins: bool, qc: bool = False):
    wh = Warehouse(code="WH-ONCE", name="Main store", warehouse_type="MAIN",
                   is_bin_managed=bins, is_active=True)
    item = Item(code="ELE-GEN-0101", name="Redmi Note 13", uom_code="NOS",
                requires_qi=qc, is_active=True)
    db.add_all([wh, item])
    await db.commit()
    return wh, item


async def _grn(client, headers, wh, item, qty=10, **extra):
    created = await client.post("/api/warehouse/receipts", json={
        "receipt_type": "PURCHASE", "grn_date": "2026-12-13", "warehouse_id": wh.id,
        "items": [{"item_id": item.id, "received_qty": qty, **extra}],
    }, headers=headers)
    assert created.status_code == 201, created.text
    return created.json()


async def _fresh(db) -> None:
    """End the test session's transaction. Under REPEATABLE READ it would otherwise keep
    answering from the snapshot it took before the requests ran — the very effect
    `run_once.lock_current` exists to step around on the server."""
    await db.commit()


async def _on_hand(db, item_id: int) -> Decimal:
    await _fresh(db)
    return Decimal(str(await db.scalar(
        select(func.coalesce(func.sum(Stock.total_qty), 0))
        .where(Stock.item_id == item_id)) or 0))


def _codes(responses):
    return sorted(r.json().get("error_code", "OK") if r.status_code != 200 else "OK"
                  for r in responses)


async def test_two_grn_submits_at_once_add_the_stock_once(db, client, make_user, login):
    """A warehouse with no locations: Submit puts the goods straight into stock."""
    wh, item = await _store(db, bins=False)
    await make_user(username="ravi", permissions=STORE)
    headers = await login("ravi", "pw")
    grn = await _grn(client, headers, wh, item, qty=10)

    first, second = await asyncio.gather(
        client.post(f"/api/warehouse/receipts/{grn['id']}/submit", headers=headers),
        client.post(f"/api/warehouse/receipts/{grn['id']}/submit", headers=headers))

    assert _codes([first, second]) == ["ALREADY_DONE", "OK"], (first.text, second.text)
    refused = first if first.status_code != 200 else second
    assert refused.status_code == 409
    assert grn["grn_no"] in refused.json()["error"]
    assert "already submitted" in refused.json()["error"]
    assert await _on_hand(db, item.id) == Decimal("10")


async def test_two_qc_completes_at_once_raise_one_putaway_task(db, client, make_user, login):
    wh, item = await _store(db, bins=True, qc=True)
    await make_user(username="ravi", permissions=STORE)
    headers = await login("ravi", "pw")
    grn = await _grn(client, headers, wh, item, qty=4)
    assert (await client.post(f"/api/warehouse/receipts/{grn['id']}/submit",
                              headers=headers)).status_code == 200
    inspection_id = (await client.get("/api/warehouse/inspections",
                                      headers=headers)).json()["items"][0]["id"]
    line = (await client.get(f"/api/warehouse/inspections/{inspection_id}",
                             headers=headers)).json()["items"][0]
    saved = await client.put(f"/api/warehouse/inspections/{inspection_id}", json={
        "inspection_date": "2026-12-13", "receipt_id": grn["id"], "warehouse_id": wh.id,
        "inspection_type": "INCOMING",
        "items": [{"receipt_item_id": line["receipt_item_id"], "item_id": item.id,
                   "inspected_qty": 4, "accepted_qty": 4, "result": "PASSED"}],
    }, headers=headers)
    assert saved.status_code == 200, saved.text

    results = await asyncio.gather(*[
        client.post(f"/api/warehouse/inspections/{inspection_id}/complete",
                    headers=headers) for _ in range(2)])

    assert _codes(results) == ["ALREADY_DONE", "OK"], [r.text for r in results]
    await _fresh(db)
    tasks = await db.scalar(select(func.count()).select_from(PutawayTask)
                            .where(PutawayTask.grn_id == grn["id"]))
    assert tasks == 1


async def test_two_putaway_confirms_at_once_shelve_the_goods_once(
        db, client, make_user, login):
    wh, item = await _store(db, bins=True)
    shelf = Bin(warehouse_id=wh.id, code="R1-S2", name="Rack 1 Shelf 2",
                bin_type="BIN", is_active=True)
    db.add(shelf)
    await db.commit()
    await make_user(username="ravi", permissions=STORE)
    headers = await login("ravi", "pw")
    grn = await _grn(client, headers, wh, item, qty=10)
    assert (await client.post(f"/api/warehouse/receipts/{grn['id']}/submit",
                              headers=headers)).status_code == 200
    task_id = (await client.get("/api/warehouse/putaways",
                                headers=headers)).json()["items"][0]["id"]

    results = await asyncio.gather(*[
        client.post(f"/api/warehouse/putaways/{task_id}/confirm",
                    json={"actual_bin_id": shelf.id, "qty": 10}, headers=headers)
        for _ in range(2)])

    assert _codes(results) == ["ALREADY_DONE", "OK"], [r.text for r in results]
    await _fresh(db)
    on_shelf = await db.scalar(select(func.coalesce(func.sum(Stock.total_qty), 0))
                               .where(Stock.item_id == item.id, Stock.bin_id == shelf.id))
    assert Decimal(str(on_shelf)) == Decimal("10")
    assert await _on_hand(db, item.id) == Decimal("10")


async def test_the_same_press_sent_again_gets_the_first_answer(
        db, client, make_user, login, session_factory):
    """The browser re-sending a request whose answer was lost: same key, same answer,
    nothing runs again — and no "already done" refusal for the person's own press."""
    from app.main import app
    app.state.press_session_factory = session_factory
    try:
        wh, item = await _store(db, bins=False)
        await make_user(username="ravi", permissions=STORE)
        headers = {**await login("ravi", "pw"), "Idempotency-Key": "press-grn-0001-abcdef"}
        grn = await _grn(client, {k: v for k, v in headers.items()
                                  if k != "Idempotency-Key"}, wh, item, qty=6)
        url = f"/api/warehouse/receipts/{grn['id']}/submit"

        first = await client.post(url, headers=headers)
        again = await client.post(url, headers=headers)

        assert first.status_code == 200, first.text
        assert again.status_code == 200, again.text
        assert again.headers.get("idempotent-replay") == "true"
        assert again.json()["status"] == first.json()["status"]
        assert await _on_hand(db, item.id) == Decimal("6")
        await _fresh(db)
        assert await db.scalar(select(func.count()).select_from(PressRecord)) == 1
    finally:
        app.state.press_session_factory = None


async def test_a_new_press_on_a_done_step_is_told_who_did_it(db, client, make_user, login):
    wh, item = await _store(db, bins=False)
    await make_user(username="ravi", full_name="Ravi Kumar", permissions=STORE)
    headers = await login("ravi", "pw")
    grn = await _grn(client, headers, wh, item, qty=3)
    url = f"/api/warehouse/receipts/{grn['id']}/submit"
    assert (await client.post(url, headers=headers)).status_code == 200

    again = await client.post(url, headers=headers)

    assert again.status_code == 409
    body = again.json()
    assert body["error_code"] == "ALREADY_DONE"
    assert body["title"] == "Already submitted"
    assert "Ravi Kumar" in body["error"]
    await _fresh(db)
    assert await db.scalar(select(func.count()).select_from(StockMovement)
                           .where(StockMovement.item_id == item.id)) == 1


async def test_a_grn_saved_from_an_older_copy_is_refused(db, client, make_user, login):
    wh, item = await _store(db, bins=False)
    await make_user(username="sita", full_name="Sita Devi", permissions=STORE)
    headers = await login("sita", "pw")
    grn = await _grn(client, headers, wh, item, qty=5)
    body = {"receipt_type": "PURCHASE", "grn_date": "2026-12-13", "warehouse_id": wh.id,
            "items": [{"item_id": item.id, "received_qty": 7}],
            "expected_updated_at": grn["updated_at"]}

    first = await client.put(f"/api/warehouse/receipts/{grn['id']}", json=body,
                             headers=headers)
    assert first.status_code == 200, first.text
    await asyncio.sleep(1.1)          # DATETIME keeps whole seconds
    second_body = {**body, "items": [{"item_id": item.id, "received_qty": 9}],
                   "expected_updated_at": first.json()["updated_at"]}
    assert (await client.put(f"/api/warehouse/receipts/{grn['id']}", json=second_body,
                             headers=headers)).status_code == 200

    stale = await client.put(f"/api/warehouse/receipts/{grn['id']}", json={
        **body, "items": [{"item_id": item.id, "received_qty": 1}]}, headers=headers)

    assert stale.status_code == 409, stale.text
    assert stale.json()["title"] == "Changed by someone else"
    assert grn["grn_no"] in stale.json()["error"]


async def test_two_grns_on_one_order_cannot_both_take_what_it_owes(
        db, client, make_user, login):
    from app.modules.procurement.models import POItem, PurchaseOrder
    from app.shared.enums import POStatus, POVendorStatus
    from app.shared.models.master import Vendor

    wh, item = await _store(db, bins=False)
    vendor = Vendor(code="V-ONCE", name="Naveen Traders", is_active=True)
    db.add(vendor)
    await db.flush()
    po = PurchaseOrder(po_no="PO-ONCE-1", vendor_id=vendor.id, vendor_name=vendor.name,
                       status=POStatus.ACCEPTED_BY_SUPPLIER.value, facility_id=wh.id,
                       vendor_status=POVendorStatus.ACCEPTED.value)
    db.add(po)
    await db.flush()
    po_line = POItem(po_id=po.id, item_id=item.id, item_code=item.code,
                     quantity=10, rate=1, amount=10)
    db.add(po_line)
    await db.commit()
    await make_user(username="ravi", permissions=STORE)
    headers = await login("ravi", "pw")
    body = {"receipt_type": "PURCHASE", "grn_date": "2026-12-13", "warehouse_id": wh.id,
            "po_id": po.id, "vendor_id": vendor.id,
            "items": [{"item_id": item.id, "po_item_id": po_line.id,
                       "ordered_qty": 10, "received_qty": 10}]}

    results = await asyncio.gather(*[
        client.post("/api/warehouse/receipts", json=body, headers=headers)
        for _ in range(2)])

    statuses = sorted(r.status_code for r in results)
    assert statuses == [201, 422], [r.text for r in results]
    refused = next(r for r in results if r.status_code == 422)
    assert "PO-ONCE-1" in refused.text or "left" in refused.text.lower(), refused.text
