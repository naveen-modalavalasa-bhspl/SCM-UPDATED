"""A serial or IMEI is unique within its ITEM, never across items (2026-12-13).

A phone and its charger may both carry serial `A1001`. The GRN has always accepted
that. Everything after it looked units up by the code alone, so on one issue the
second `A1001` was filed over the first: outward QC lost a unit, the packer was told
"already packed" / "not issued against", the packing list printed the phone's IMEI on
the charger, and the receiving GRN gave the charger the phone's batch.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.exceptions import ValidationError
from app.modules.warehouse import models as m
from app.modules.warehouse import schemas as s
from app.modules.warehouse import service
from app.modules.warehouse.enums import (
    IssueStatus, QcStatus, RECEIPT_CREATE, RECEIPT_VIEW, SerialStatus,
)
from app.shared.models.master import Item
from app.shared.models.warehouse import Warehouse

pytestmark = pytest.mark.asyncio

PHONE_IMEI = "861234500000011"


async def _issue_with_two_a1001s(db):
    """One posted issue: a Redmi phone `A1001` (with an IMEI) and a charger `A1001`."""
    wh = Warehouse(code="WH-U", name="Central WH", warehouse_type="MAIN",
                   is_bin_managed=False, is_active=True)
    phone = Item(code="MOB-GEN-0001", name="Redmi Note 13", uom_code="NOS",
                 is_serial_tracked=True, is_imei_tracked=True, is_active=True)
    charger = Item(code="ACC-GEN-0001", name="Phone charger", uom_code="NOS",
                   is_serial_tracked=True, is_active=True)
    db.add_all([wh, phone, charger])
    await db.flush()
    issue = m.MaterialIssue(issue_no="WHI-U-0001", issue_date=date(2026, 12, 13),
                            warehouse_id=wh.id, status=IssueStatus.ISSUED.value,
                            is_stock_posted=True, qc_status=QcStatus.NOT_REQUIRED.value)
    db.add(issue)
    await db.flush()
    phone_line = m.MaterialIssueLine(issue_id=issue.id, item_id=phone.id,
                                     item_code=phone.code, item_name=phone.name,
                                     requested_qty=1, issued_qty=1)
    charger_line = m.MaterialIssueLine(issue_id=issue.id, item_id=charger.id,
                                       item_code=charger.code, item_name=charger.name,
                                       requested_qty=1, issued_qty=1)
    db.add_all([phone_line, charger_line])
    marker = service._issue_serial_markers(issue.id)[0]
    db.add_all([
        m.SerialNumber(item_id=phone.id, serial_number="A1001", imei=PHONE_IMEI,
                       warehouse_id=wh.id, status=SerialStatus.ISSUED.value,
                       remarks=marker, is_active=True),
        m.SerialNumber(item_id=charger.id, serial_number="A1001",
                       warehouse_id=wh.id, status=SerialStatus.ISSUED.value,
                       remarks=marker, is_active=True),
    ])
    await db.commit()
    issue = await service.get_issue(db, issue.id)
    return SimpleNamespace(wh=wh, phone=phone, charger=charger, issue=issue,
                           phone_line=phone_line, charger_line=charger_line)


async def test_the_issued_units_keep_both_a1001s(db):
    t = await _issue_with_two_a1001s(db)

    index = await service._issued_serial_index(db, t.issue)
    _qty, accepted = await service._issue_available_qty_and_serials(db, t.issue)

    for units in (index, accepted):
        assert units[service.unit_key(t.phone.id, "A1001")].item_id == t.phone.id
        assert units[service.unit_key(t.charger.id, "a1001")].item_id == t.charger.id


def _carton(t, *rows, no="P-1"):
    return s.ConsignmentPackageWrite(package_no=no, barcode=f"BC-{no}", items=[
        s.ConsignmentPackageItemWrite(issue_id=t.issue.id, issue_item_id=line.id,
                                      item_id=line.item_id, quantity=Decimal("1"),
                                      serial_numbers=["A1001"])
        for line in rows])


async def _dispatch(db, t):
    dispatch = m.Dispatch(dispatch_no="DSP-U-0001", dispatch_date=date(2026, 12, 13),
                          warehouse_id=t.wh.id)
    db.add(dispatch)
    await db.commit()
    # Loaded the way the service loads one: its lines, cartons and events eager.
    return await service._load(db, m.Dispatch, dispatch.id, "Dispatch", m.Dispatch.items,
                               m.Dispatch.packages, m.Dispatch.events, m.Dispatch.sources)


async def test_a_phone_and_a_charger_both_a1001_pack_into_one_carton(db):
    t = await _issue_with_two_a1001s(db)
    dispatch = await _dispatch(db, t)

    await service._apply_consignment_packages(
        db, dispatch, [t.issue], [_carton(t, t.phone_line, t.charger_line)], None)

    packed = {(row.item_id, row.serial_no) for row in dispatch.items}
    assert packed == {(t.phone.id, "A1001"), (t.charger.id, "A1001")}


async def test_the_same_phone_in_two_cartons_is_still_refused(db):
    t = await _issue_with_two_a1001s(db)
    # Two phones went out, so two cartons of one phone each is the right QUANTITY —
    # what is wrong is naming the same phone twice.
    t.phone_line.issued_qty = 2
    t.phone_line.requested_qty = 2
    db.add(m.SerialNumber(item_id=t.phone.id, serial_number="A1002", warehouse_id=t.wh.id,
                          status=SerialStatus.ISSUED.value, is_active=True,
                          remarks=service._issue_serial_markers(t.issue.id)[0]))
    await db.commit()
    t.issue = await service.get_issue(db, t.issue.id)
    dispatch = await _dispatch(db, t)

    with pytest.raises(ValidationError) as refused:
        await service._apply_consignment_packages(db, dispatch, [t.issue], [
            _carton(t, t.phone_line, no="P-1"), _carton(t, t.phone_line, no="P-2")], None)

    assert "A1001 (Redmi Note 13) is already packed" in refused.value.message


async def test_the_packing_list_never_puts_the_phones_imei_on_the_charger(db):
    t = await _issue_with_two_a1001s(db)

    source = await service.issue_dispatch_source(db, t.issue.id)

    by_item = {row["item_id"]: row for row in source["items"]}
    assert by_item[t.phone.id]["imei_by_serial"] == {"A1001": PHONE_IMEI}
    assert by_item[t.charger.id]["imei_by_serial"] == {}


def test_the_receiving_grn_gives_each_item_its_own_batch():
    from app.modules.warehouse.tests.test_warehouse_rules import _dispatch_line
    phone_batch, charger_batch = 70, 20
    lines = [_dispatch_line(item_id=1, item_code="MOB", serial_no="A1001"),
             _dispatch_line(item_id=2, item_code="ACC", serial_no="A1001")]
    serial_batch = {service.unit_key(1, "A1001"): phone_batch,
                    service.unit_key(2, "A1001"): charger_batch}
    batches = {phone_batch: SimpleNamespace(id=phone_batch, batch_no="B-PHONE-07",
                                            mfg_date=None, expiry_date=None),
               charger_batch: SimpleNamespace(id=charger_batch, batch_no="B-CHARGER-02",
                                              mfg_date=None, expiry_date=None)}

    rows = service._group_dispatch_lines(lines, serial_batch, batches, {})

    assert {row["item_id"]: row["batch_no"] for row in rows} == {
        1: "B-PHONE-07", 2: "B-CHARGER-02"}


async def test_a_grn_refuses_an_imei_already_in_the_items_stock(
        db, client, make_user, login):
    wh = Warehouse(code="WH-I", name="Central WH", warehouse_type="MAIN",
                   is_bin_managed=False, is_active=True)
    redmi = Item(code="MOB-GEN-0002", name="Redmi Note 13", uom_code="NOS",
                 is_imei_tracked=True, is_active=True)
    realme = Item(code="MOB-GEN-0003", name="Realme 12", uom_code="NOS",
                  is_imei_tracked=True, is_active=True)
    db.add_all([wh, redmi, realme])
    await db.flush()
    db.add(m.SerialNumber(item_id=redmi.id, serial_number=PHONE_IMEI, imei=PHONE_IMEI,
                          warehouse_id=wh.id, status=SerialStatus.AVAILABLE.value,
                          is_active=True))
    await db.commit()
    await make_user(username="store", permissions=[RECEIPT_CREATE, RECEIPT_VIEW])
    headers = await login("store", "pw")

    def grn(item):
        return client.post("/api/warehouse/receipts", json={
            "receipt_type": "PURCHASE", "grn_date": "2026-12-13", "warehouse_id": wh.id,
            "items": [{"item_id": item.id, "received_qty": 1,
                       "imei_numbers": [PHONE_IMEI]}]}, headers=headers)

    again = await grn(redmi)
    other_item = await grn(realme)

    assert again.status_code == 422, again.text
    assert f"IMEI {PHONE_IMEI} is already recorded for Redmi Note 13" in again.json()["error"]
    assert "in stock at Central WH" in again.json()["error"]
    assert other_item.status_code == 201, other_item.text
