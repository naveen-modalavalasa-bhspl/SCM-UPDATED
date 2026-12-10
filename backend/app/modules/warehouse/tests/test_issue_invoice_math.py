"""Issue invoices (2026-12-10): the arithmetic, the tax suggestion and both downloads.

Pure — no database. The sample is the paper bill the screen replaced (TR00309), and
every figure on it has to come back exactly.
"""
from datetime import date
from decimal import Decimal as D
from io import BytesIO

import pytest

from app.modules.warehouse import invoice_math as im
from app.modules.warehouse.invoice_documents import build_pdf, build_xlsx
from app.modules.warehouse.issue_invoices import pan_from_gstin, suggest_tax_mode

BILL = [  # qty, rate (tax included), taxable, cgst, total — off the paper bill
    (2, "253.56", "482.97", "12.07", "507.12"),
    (4, "230.63", "878.59", "21.96", "922.52"),
    (3, "240.00", "685.71", "17.14", "720.00"),
    (9, "199.80", "1712.57", "42.81", "1798.20"),
    (2, "220.35", "419.71", "10.49", "440.70"),
    (3, "202.96", "579.89", "14.50", "608.88"),
]


def _bill_lines(mode=im.CGST_SGST):
    return [im.price_line(im.LineIn(D(q), D(r), D("5")), tax_mode=mode, rate_includes_tax=True)
            for q, r, *_ in BILL]


def test_every_line_of_the_paper_bill_comes_back():
    for line, (_q, _r, taxable, cgst, total) in zip(_bill_lines(), BILL):
        assert line.taxable_amt == D(taxable)
        assert line.cgst_amt == D(cgst)
        assert line.sgst_amt == D(cgst)
        assert line.total_amt == D(total)
        assert line.igst_amt == D("0.00")


def test_the_footer_of_the_paper_bill_comes_back():
    t = im.totals(_bill_lines(), tax_mode=im.CGST_SGST, discount_pct=D("5"))
    assert (t.sub_total, t.discount_amt, t.gst_total, t.net_payable) == (
        D("4997.42"), D("249.87"), D("226.07"), D("4747.55"))
    assert t.item_count == 6 and t.unit_count == 23
    five = next(s for s in t.slabs if s["rate"] == 5)
    assert (five["taxable"], five["cgst"], five["sgst"]) == (D("4521.48"), D("113.04"), D("113.04"))
    # The summary always carries the standard rows, even at zero.
    assert [int(s["rate"]) for s in t.slabs] == [0, 5, 12, 18, 28]


def test_tax_is_worked_off_the_unrounded_taxable():
    # 878.5904 x 2.5% = 21.9648 -> 21.96; rounding the taxable first says 21.97.
    line = im.price_line(im.LineIn(D(4), D("230.63"), D(5)), tax_mode=im.CGST_SGST,
                         rate_includes_tax=True)
    assert line.cgst_amt == D("21.96")


def test_rate_without_tax_plus_tax_adds_back_to_the_rate():
    """The "241.49 + 12.07 tax" under every inclusive rate must add up to it."""
    for line, (_q, rate, *_rest) in zip(_bill_lines(), BILL):
        assert line.base_rate + line.unit_tax == D(rate)
    first = _bill_lines()[0]
    assert (first.base_rate, first.unit_tax) == (D("241.49"), D("12.07"))


def test_igst_takes_the_whole_rate_in_one_column():
    lines = _bill_lines(im.IGST)
    assert lines[0].igst_pct == 5 and lines[0].cgst_pct == 0
    assert lines[0].igst_amt == D("24.15")         # 482.9714 x 5%
    t = im.totals(lines, tax_mode=im.IGST, discount_pct=D("5"))
    assert t.net_payable == D("4747.55")             # the money does not move
    five = next(s for s in t.slabs if s["rate"] == 5)
    assert five["igst"] == D("226.07") and five["cgst"] == D("0.00")


def test_rate_excluding_tax_adds_the_tax_on_top():
    line = im.price_line(im.LineIn(D(2), D("253.56"), D(5)), tax_mode=im.CGST_SGST,
                         rate_includes_tax=False)
    assert line.taxable_amt == D("507.12")
    assert line.cgst_amt == D("12.68") and line.sgst_amt == D("12.68")
    assert line.total_amt == D("532.48")
    assert (line.base_rate, line.unit_tax) == (D("253.56"), D("12.68"))


def test_mixed_slabs_adjust_and_rounding():
    lines = [
        im.price_line(im.LineIn(D(1), D("118"), D(18)), tax_mode=im.CGST_SGST, rate_includes_tax=True),
        im.price_line(im.LineIn(D(2), D("112"), D(12)), tax_mode=im.CGST_SGST, rate_includes_tax=True),
    ]
    t = im.totals(lines, tax_mode=im.CGST_SGST, adjust_amt=D("-0.30"), round_off=True)
    assert t.sub_total == D("342.00")
    assert t.net_payable == D("342.00")               # 341.70 rounds back to 342
    assert t.rounding_amt == D("0.30")
    by_rate = {int(s["rate"]): s for s in t.slabs}
    assert by_rate[18]["taxable"] == D("100.00") and by_rate[12]["taxable"] == D("200.00")
    assert t.gst_total == D("42.00")


def test_a_non_standard_rate_gets_its_own_row():
    line = im.price_line(im.LineIn(D(1), D("100"), D("3")), tax_mode=im.CGST_SGST,
                         rate_includes_tax=False)
    rates = [s["rate"] for s in im.totals([line], tax_mode=im.CGST_SGST).slabs]
    assert D("3") in rates and len(rates) == 6


@pytest.mark.parametrize("amount,words", [
    ("4747.55", "Four Thousand Seven Hundred Forty Seven Rupees Fifty Five Paise Only"),
    ("100", "One Hundred Rupees Only"),
    ("1250000.05", "Twelve Lakh Fifty Thousand Rupees Five Paise Only"),
    ("31000000", "Three Crore Ten Lakh Rupees Only"),
    ("0", "Zero Rupees Only"),
])
def test_amount_in_words_reads_the_indian_way(amount, words):
    assert im.amount_in_words(D(amount)) == words


def test_pan_is_read_out_of_the_gstin():
    assert pan_from_gstin("37AADCB5486B1ZR") == "AADCB5486B"
    assert pan_from_gstin("short") is None


@pytest.mark.parametrize("seller,buyer,mode", [
    ({"gstin": "37AADCB5486B1ZR"}, {"gstin": "37AAAAA0000A1Z5"}, "CGST_SGST"),
    ({"gstin": "37AADCB5486B1ZR"}, {"gstin": "36AAAAA0000A1Z5"}, "IGST"),
    ({"state": "Andhra Pradesh"}, {"state": "Telangana"}, "IGST"),
    ({"state": "Andhra Pradesh"}, {"state": "andhra pradesh"}, "CGST_SGST"),
    ({}, {}, "CGST_SGST"),
])
def test_the_tax_mode_suggestion(seller, buyer, mode):
    answer = suggest_tax_mode(seller, buyer)
    assert answer["tax_mode"] == mode and answer["reason"]


def _view(status="APPROVED", mode="CGST_SGST"):
    lines = _bill_lines(mode)
    t = im.totals(lines, tax_mode=mode, discount_pct=D("5"))
    return {
        "id": 1, "invoice_no": "TR00309", "invoice_date": date(2026, 12, 5), "status": status,
        "tax_mode": mode, "invoice_type": "Credit", "issue_no": "WHI0045",
        "seller": {"name": "BAVYA HEALTH SERVICES PVT LTD", "address": "Vijayawada",
                   "gstin": "37AADCB5486B1ZR", "pan": "AADCB5486B"},
        "buyer": {"name": "Satrasala LIP", "gstin": "37AADCB5486B1ZR"},
        "lines": [{"item_name": f"Item {i}", "pack": "15S", "mrp": None, "hsn_code": "30049099",
                   "batch_no": f"B{i}", "expiry_date": date(2028, 7, 1), "qty": ln.qty,
                   "rate": ln.rate, "taxable_amt": ln.taxable_amt, "cgst_pct": ln.cgst_pct,
                   "cgst_amt": ln.cgst_amt, "sgst_pct": ln.sgst_pct, "sgst_amt": ln.sgst_amt,
                   "igst_pct": ln.igst_pct, "igst_amt": ln.igst_amt, "total_amt": ln.total_amt}
                  for i, ln in enumerate(lines, start=1)],
        "slabs": t.slabs, "sub_total": t.sub_total, "discount_pct": D("5"),
        "discount_amt": t.discount_amt, "gst_total": t.gst_total, "adjust_amt": t.adjust_amt,
        "rounding_amt": t.rounding_amt, "net_payable": t.net_payable,
        "item_count": t.item_count, "unit_count": t.unit_count,
        "amount_in_words": im.amount_in_words(t.net_payable), "note": "E.&O.E",
        "irn_no": "", "approved_by_name": "Approver", "approved_at": date(2026, 12, 6),
        "created_by_name": "Store",
    }


@pytest.mark.parametrize("mode", ["CGST_SGST", "IGST"])
@pytest.mark.parametrize("copy", ["ORIGINAL", "ALL"])
def test_the_pdf_builds(mode, copy):
    body = build_pdf(_view(mode=mode), copy)
    assert body.startswith(b"%PDF") and len(body) > 2000


def test_an_unapproved_pdf_still_builds():
    assert build_pdf(_view(status="PENDING_APPROVAL")).startswith(b"%PDF")


@pytest.mark.parametrize("mode", ["CGST_SGST", "IGST"])
def test_the_sheet_carries_the_same_figures(mode):
    from openpyxl import load_workbook

    wb = load_workbook(BytesIO(build_xlsx(_view(mode=mode))))
    values = [c for row in wb.active.iter_rows(values_only=True) for c in row if c is not None]
    assert "GST INVOICE" in values and "Product Name" in values
    assert 4747.55 in values and 507.12 in values
    assert ("IGST %" in values) == (mode == "IGST")
