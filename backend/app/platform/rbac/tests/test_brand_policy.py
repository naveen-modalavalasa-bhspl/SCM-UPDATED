"""The brand picker is a permission per document (2026-12-13)."""
from types import SimpleNamespace

import pytest

from app.core.exceptions import PermissionError_
from app.platform.rbac import brand_policy
from app.platform.rbac import permissions as perms

pytestmark = pytest.mark.asyncio

LOGITECH = {"brand_id": 7, "brand_name": "Logitech"}
DELL = {"brand_id": 9, "brand_name": "Dell"}
ANY = {"brand_id": 0}


def test_what_counts_as_a_brand_change():
    assert not brand_policy.is_brand_change(LOGITECH, LOGITECH)
    assert not brand_policy.is_brand_change(LOGITECH, ANY)        # names none: keeps it
    assert brand_policy.is_brand_change(LOGITECH, DELL)
    assert brand_policy.is_brand_change(ANY, DELL)                # a pick where none was
    assert brand_policy.is_brand_change(None, DELL)
    assert brand_policy.is_brand_change(
        {"brand_id": 7, "variant_id": 1}, {"brand_id": 7, "variant_id": 2})


def test_every_document_code_is_catalogued_and_inherits_its_create_right():
    catalogued = {p.code: p for p in perms.ALL_PERMISSIONS}
    for code, source in {
        perms.BRAND_PICK_INDENT: perms.INDENT_CREATE,
        perms.BRAND_CHANGE_ALLOCATION: perms.ALLOCATION_CREATE,
        perms.BRAND_CHANGE_REQUISITION: perms.REQUISITION_CREATE,
        perms.BRAND_CHANGE_RFQ: perms.RFQ_CREATE,
        perms.BRAND_CHANGE_PO: perms.PO_CREATE,
        perms.BRAND_CHANGE_GRN: perms.RECEIPT_CREATE,
        perms.BRAND_CHANGE_ISSUE: perms.ISSUE_CREATE,
        perms.BRAND_CHANGE_RETURN: perms.RETURN_CREATE,
    }.items():
        assert code in catalogued, code
        # Filed beside its document, so the Roles screen shows it in that group.
        assert catalogued[code].resource == catalogued[source].resource, code
        assert perms.INHERITS_GRANTS_FROM[code] == source, code


async def test_a_role_without_the_code_is_refused_in_a_sentence(db, make_user):
    clerk = await make_user(employee_id=51, username="clerk", full_name="PO Clerk",
                            permissions=[perms.PO_CREATE])

    with pytest.raises(PermissionError_) as refused:
        await brand_policy.assert_brand_allowed(
            db, clerk, code=perms.BRAND_CHANGE_PO, carried=LOGITECH, chosen=DELL,
            label="USB mouse")

    assert refused.value.message.startswith(
        "USB mouse: you may not change the brand on a purchase order (Logitech → Dell)")
    assert refused.value.title == "Brand change not allowed"


async def test_a_role_with_the_code_may_change_it_and_anyone_may_keep_it(db, make_user):
    senior = await make_user(employee_id=52, username="senior",
                             permissions=[perms.BRAND_CHANGE_PO])
    clerk = await make_user(employee_id=53, username="clerk2", permissions=[])

    await brand_policy.assert_brand_allowed(
        db, senior, code=perms.BRAND_CHANGE_PO, carried=LOGITECH, chosen=DELL)
    await brand_policy.assert_brand_allowed(
        db, clerk, code=perms.BRAND_CHANGE_PO, carried=LOGITECH, chosen=LOGITECH)
    await brand_policy.assert_brand_allowed(
        db, None, code=perms.BRAND_CHANGE_PO, carried=LOGITECH, chosen=DELL)  # system


async def test_suppliers_follow_the_company_switch(db):
    from app.platform.settings.service import set_setting

    await brand_policy.assert_supplier_brand(db, carried=LOGITECH, chosen=DELL)  # default on
    await set_setting(db, brand_policy.SUPPLIER_SETTING, False, "bool")
    await db.commit()

    with pytest.raises(PermissionError_) as refused:
        await brand_policy.assert_supplier_brand(db, carried=LOGITECH, chosen=DELL,
                                                 label="USB mouse")
    assert "the buyer asked for Logitech" in refused.value.message
    await brand_policy.assert_supplier_brand(db, carried=LOGITECH, chosen=LOGITECH)
