"""The rules of the Consumption module that need no database (2026-12-07)."""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.core.exceptions import ValidationError
from app.modules.consumption import service
from app.modules.consumption.enums import EntryType, WastageReason
from app.platform.rbac import permissions as perms
from app.platform.rbac.page_registry import PAGES
from app.shared.enums import RefType

TODAY = date(2026, 12, 7)


class _Item:
    def __init__(self, serial=False, imei=False):
        self.is_serial_tracked, self.is_imei_tracked = serial, imei


def test_a_wastage_entry_must_say_why():
    with pytest.raises(ValidationError):
        service.check_entry(EntryType.WASTAGE, None, None, TODAY)
    why, _ = service.check_entry(EntryType.WASTAGE, WastageReason.EXPIRED, None, TODAY)
    assert why == "EXPIRED"


def test_a_consumption_entry_carries_no_reason():
    """A reason sent anyway is dropped, so the two kinds read the same when listed."""
    why, _ = service.check_entry(EntryType.CONSUMPTION, WastageReason.DAMAGED, None, TODAY)
    assert why is None


def test_the_date_defaults_to_today_and_cannot_be_in_the_future():
    assert service.check_entry(EntryType.CONSUMPTION, None, None, TODAY)[1] == TODAY
    past = TODAY - timedelta(days=3)
    assert service.check_entry(EntryType.CONSUMPTION, None, past, TODAY)[1] == past
    with pytest.raises(ValidationError):
        service.check_entry(EntryType.CONSUMPTION, None, TODAY + timedelta(days=1), TODAY)


def test_each_entry_type_posts_under_its_own_ledger_head():
    """The same two heads the clinic feed uses; summing them would deduct twice."""
    assert service.ref_type_for("CONSUMPTION") == RefType.CONSUMPTION.value
    assert service.ref_type_for("WASTAGE") == RefType.WASTAGE.value
    assert RefType.CONSUMPTION.value != RefType.WASTAGE.value


def test_serial_and_imei_items_are_refused_other_items_are_not():
    assert service.untrackable(_Item(serial=True))
    assert service.untrackable(_Item(imei=True))
    assert service.untrackable(_Item()) is None


def test_slices_survive_json_with_exact_decimals():
    """A reversal reads these back, so a quantity must not pick up a float's error."""
    out = service.slices_to_json([{
        "bin_id": 3, "batch_id": None, "project_id": 0, "brand_id": None,
        "qty": Decimal("0.1") + Decimal("0.2"), "rate": Decimal("12.3400")}])
    assert out[0]["qty"] == "0.3" and out[0]["batch_id"] == 0
    assert Decimal(out[0]["rate"]) == Decimal("12.34")


def test_the_new_permissions_and_pages_are_catalogued():
    codes = {p.code for p in perms.ALL_PERMISSIONS}
    for code in (perms.CONSUMPTION_VIEW, perms.CONSUMPTION_CREATE,
                 perms.CONSUMPTION_REVERSE, perms.CONSUMPTION_VIEW_ALL):
        assert code in codes
    pages = {p.code: p for p in PAGES}
    assert pages["con_record"].parent == pages["con_entries"].parent == "grp_consumption"
    # Not the front door of anything else: it sorts after Accounts.
    assert pages["grp_consumption"].sort_order > pages["grp_accounts"].sort_order
