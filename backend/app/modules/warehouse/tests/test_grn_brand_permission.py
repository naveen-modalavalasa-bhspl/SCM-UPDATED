"""A GRN may receive another brand than ordered only with `receipt.change_brand`
(2026-12-13) — checked on the server, whatever the screen shows."""
import pytest

from app.modules.warehouse.enums import RECEIPT_CREATE, RECEIPT_VIEW
from app.platform.rbac import permissions as perms
from app.shared.models.master import Brand, BrandItemMapping, Item
from app.shared.models.warehouse import Warehouse

pytestmark = pytest.mark.asyncio


async def _store(db):
    wh = Warehouse(code="WH-BR", name="Central WH", warehouse_type="MAIN",
                   is_bin_managed=False, is_active=True)
    mouse = Item(code="ITM-GEN-0077", name="USB mouse", uom_code="NOS", is_active=True)
    dell = Brand(code="DELL", name="Dell", is_active=True)
    db.add_all([wh, mouse, dell])
    await db.flush()
    db.add(BrandItemMapping(item_id=mouse.id, brand_id=dell.id, is_active=True))
    await db.commit()
    return wh, mouse, dell


def _grn(wh, mouse, dell):
    return {"receipt_type": "PURCHASE", "grn_date": "2026-12-13", "warehouse_id": wh.id,
            "items": [{"item_id": mouse.id, "received_qty": 4, "brand_id": dell.id}]}


async def test_a_storekeeper_without_the_code_cannot_name_a_brand(db, client, make_user, login):
    wh, mouse, dell = await _store(db)
    await make_user(username="store", permissions=[RECEIPT_CREATE, RECEIPT_VIEW])
    headers = await login("store", "pw")

    refused = await client.post("/api/warehouse/receipts", json=_grn(wh, mouse, dell),
                                headers=headers)

    assert refused.status_code == 403, refused.text
    assert refused.json()["title"] == "Brand change not allowed"
    assert "receive another brand than the order named (any brand → Dell)" in refused.json()["error"]


async def test_with_the_code_the_brand_is_received(db, client, make_user, login):
    wh, mouse, dell = await _store(db)
    await make_user(username="store", permissions=[RECEIPT_CREATE, RECEIPT_VIEW,
                                                   perms.BRAND_CHANGE_GRN])
    headers = await login("store", "pw")

    saved = await client.post("/api/warehouse/receipts", json=_grn(wh, mouse, dell),
                              headers=headers)

    assert saved.status_code == 201, saved.text
    assert saved.json()["items"][0]["brand_name"] == "Dell"
