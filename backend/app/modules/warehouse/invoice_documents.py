"""PDF and Excel of an issue invoice (2026-12-10).

Both are drawn from `issue_invoices.invoice_view` — the SAVED figures, never priced
again off today's batch rates — in the layout of the paper bill (TR00309): GST
INVOICE, the seller on the left, TO on the right, the invoice facts, the line table
with CGST/SGST (or IGST) split in two columns each, the slab summary, the totals,
the amount in words, IRN NO and "For <seller>".

The PDF uses the core Helvetica font so it renders identically on every server;
that font has no rupee glyph, so amounts print as plain figures ("4747.55"), as on
the paper bill.
"""
from __future__ import annotations

from decimal import Decimal
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

COPIES = ("ORIGINAL", "DUPLICATE", "TRIPLICATE")
_INK = colors.HexColor("#1f2937")
_MUTED = colors.HexColor("#6b7280")
_RULE = colors.HexColor("#9ca3af")
_HEAD = colors.HexColor("#eef2f7")


def _n(value, places: int = 2) -> str:
    if value is None or value == "":
        return ""
    return f"{Decimal(str(value)):.{places}f}"


def _pct(value) -> str:
    if value is None:
        return ""
    text = f"{Decimal(str(value)):.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _qty(value) -> str:
    if value is None:
        return ""
    text = f"{Decimal(str(value)):.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _exp(value) -> str:
    """Exp as on the bill: 7/2028."""
    if not value:
        return ""
    if isinstance(value, str):
        parts = value.split("-")
        return f"{int(parts[1])}/{parts[0]}" if len(parts) >= 2 else value
    return f"{value.month}/{value.year}"


def _date(value) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        y, mth, d = (value[:10].split("-") + ["", "", ""])[:3]
        return f"{d}/{mth}/{y}"
    return value.strftime("%d/%m/%Y")


def _is_igst(view: dict) -> bool:
    return view.get("tax_mode") == "IGST"


def _status_banner(view: dict) -> str | None:
    status = view.get("status")
    if status == "APPROVED":
        return None
    return {"DRAFT": "DRAFT — NOT SUBMITTED", "PENDING_APPROVAL": "AWAITING APPROVAL",
            "RETURNED": "RETURNED FOR CORRECTION", "REJECTED": "REJECTED",
            "CANCELLED": "CANCELLED"}.get(status, status)


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #

def build_pdf(view: dict, copy: str = "ORIGINAL") -> bytes:
    copies = COPIES if copy == "ALL" else ((copy,) if copy in COPIES else ("ORIGINAL",))
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=10 * mm,
                            rightMargin=10 * mm, topMargin=8 * mm, bottomMargin=8 * mm,
                            title=f"GST Invoice {view.get('invoice_no') or ''}".strip(),
                            author=(view.get("seller") or {}).get("name") or "")
    story = []
    for index, label in enumerate(copies):
        if index:
            from reportlab.platypus import PageBreak
            story.append(PageBreak())
        story.extend(_pdf_page(view, label, doc.width))
    doc.build(story)
    return buffer.getvalue()


def _styles():
    base = ParagraphStyle("b", fontName="Helvetica", fontSize=7.5, leading=9.2, textColor=_INK)
    return {
        "base": base,
        "small": ParagraphStyle("s", parent=base, fontSize=6.8, leading=8.2),
        "muted": ParagraphStyle("m", parent=base, textColor=_MUTED, fontSize=6.8),
        "bold": ParagraphStyle("bd", parent=base, fontName="Helvetica-Bold"),
        "title": ParagraphStyle("t", parent=base, fontName="Helvetica-Bold", fontSize=12,
                                leading=14, alignment=1),
        "right": ParagraphStyle("r", parent=base, alignment=2),
        "head": ParagraphStyle("h", parent=base, fontName="Helvetica-Bold", fontSize=6.8,
                               leading=8, alignment=1),
        "banner": ParagraphStyle("bn", parent=base, fontName="Helvetica-Bold", fontSize=9,
                                 textColor=colors.HexColor("#b45309"), alignment=1),
        "big": ParagraphStyle("bg", parent=base, fontName="Helvetica-Bold", fontSize=12,
                              leading=14, alignment=2),
    }


def _party_lines(party: dict, st) -> list:
    rows = [Paragraph(f"<b>{_esc(party.get('name') or '—')}</b>", st["bold"])]
    if party.get("address"):
        rows.append(Paragraph(_esc(party["address"]).replace("\n", "<br/>"), st["small"]))
    bits = []
    if party.get("phone"):
        bits.append(f"Phone No: {_esc(party['phone'])}")
    if bits:
        rows.append(Paragraph(" · ".join(bits), st["small"]))
    if party.get("dl_no"):
        rows.append(Paragraph(f"DL No: {_esc(party['dl_no'])}", st["small"]))
    rows.append(Paragraph(f"GSTIN: {_esc(party.get('gstin') or '—')} &nbsp; "
                          f"Pan No: {_esc(party.get('pan') or '—')}", st["small"]))
    return rows


def _esc(text) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _pdf_page(view: dict, copy: str, width: float) -> list:
    st = _styles()
    igst = _is_igst(view)
    seller, buyer = view.get("seller") or {}, view.get("buyer") or {}
    out = []

    title = Table([[Paragraph("", st["base"]), Paragraph("GST INVOICE", st["title"]),
                    Paragraph(f"<b>{copy}</b>", st["right"])]],
                  colWidths=[width * 0.3, width * 0.4, width * 0.3])
    title.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    out.append(title)
    banner = _status_banner(view)
    if banner:
        out.append(Paragraph(banner, st["banner"]))
    out.append(Spacer(1, 2 * mm))

    facts = [
        ("Inv No", view.get("invoice_no") or "(on submit)"),
        ("Inv Date", _date(view.get("invoice_date"))),
        ("Type", view.get("invoice_type") or ""),
        ("Transport", view.get("transport") or ""),
        ("Vehicle No", view.get("vehicle_no") or ""),
        ("Ack No", view.get("ack_no") or ""),
        ("Issue No", view.get("issue_no") or ""),
    ]
    fact_rows = [[Paragraph(k, st["muted"]), Paragraph(f": <b>{_esc(v)}</b>", st["base"])]
                 for k, v in facts]
    fact_table = Table(fact_rows, colWidths=[width * 0.07, width * 0.17])
    fact_table.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 0.5),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0.5)]))
    to_block = [Paragraph("TO", st["muted"])] + _party_lines(buyer, st)
    header = Table([[_party_lines(seller, st), to_block, fact_table]],
                   colWidths=[width * 0.38, width * 0.38, width * 0.24])
    header.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, _RULE),
        ("LINEAFTER", (0, 0), (1, 0), 0.4, _RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    out.append(header)

    # ---- the lines
    tax_heads = (["IGST", ""] if igst else ["CGST", "", "SGST", ""])
    head1 = ["Product Name", "Pack", "O.MRP", "HSNCODE", "Batch No", "Exp", "Qty", "Rate",
             "Taxable\nAmt"] + tax_heads + ["Total\nAmt"]
    head2 = [""] * 9 + (["%", "T.Amt"] if igst else ["%", "T.Amt", "%", "T.Amt"]) + [""]
    data = [[Paragraph(h.replace("\n", "<br/>"), st["head"]) for h in head1],
            [Paragraph(h, st["head"]) for h in head2]]
    for ln in view.get("lines") or []:
        row = [Paragraph(_esc(ln.get("item_name") or ""), st["small"]),
               ln.get("pack") or "", _n(ln.get("mrp")) if ln.get("mrp") else "0.00",
               ln.get("hsn_code") or "", ln.get("batch_no") or "", _exp(ln.get("expiry_date")),
               _qty(ln.get("qty")), _n(ln.get("rate")), _n(ln.get("taxable_amt"))]
        if igst:
            row += [_pct(ln.get("igst_pct")), _n(ln.get("igst_amt"))]
        else:
            row += [_pct(ln.get("cgst_pct")), _n(ln.get("cgst_amt")),
                    _pct(ln.get("sgst_pct")), _n(ln.get("sgst_amt"))]
        row.append(_n(ln.get("total_amt")))
        data.append(row)
    fractions = ([0.2, 0.06, 0.06, 0.07, 0.09, 0.05, 0.04, 0.07, 0.08] +
                 ([0.04, 0.08] if igst else [0.035, 0.06, 0.035, 0.06]) + [0.08])
    scale = 1 / sum(fractions)
    lines = Table(data, colWidths=[width * f * scale for f in fractions], repeatRows=2)
    n_cols = len(head1)
    style = [
        ("FONT", (0, 2), (-1, -1), "Helvetica", 7),
        ("BOX", (0, 0), (-1, -1), 0.6, _RULE),
        ("LINEBELOW", (0, 1), (-1, 1), 0.6, _RULE),
        ("INNERGRID", (0, 0), (-1, 1), 0.3, _RULE),
        ("LINEAFTER", (0, 2), (-2, -1), 0.25, colors.HexColor("#d1d5db")),
        ("BACKGROUND", (0, 0), (-1, 1), _HEAD),
        ("ALIGN", (2, 2), (-1, -1), "RIGHT"),
        ("ALIGN", (3, 2), (5, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 2), (-1, -1), 2), ("BOTTOMPADDING", (0, 2), (-1, -1), 2),
    ]
    # Single-row headings span both header rows; the tax groups span their two columns.
    for col in list(range(0, 9)) + [n_cols - 1]:
        style.append(("SPAN", (col, 0), (col, 1)))
    style.append(("SPAN", (9, 0), (10, 0)))
    if not igst:
        style.append(("SPAN", (11, 0), (12, 0)))
    lines.setStyle(TableStyle(style))
    out.append(lines)

    # ---- slab summary | counts | totals
    tax_cols = ["IGST AMT"] if igst else ["CGST AMT", "SGST AMT"]
    slab_rows = [["", "Taxable VALUE"] + tax_cols]
    for slab in view.get("slabs") or []:
        row = [f"{_pct(slab.get('rate'))}%  :", _n(slab.get("taxable"))]
        row += [_n(slab.get("igst"))] if igst else [_n(slab.get("cgst")), _n(slab.get("sgst"))]
        slab_rows.append(row)
    slabs = Table(slab_rows, colWidths=[width * 0.05, width * 0.1] + [width * 0.08] * len(tax_cols))
    slabs.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), "Helvetica", 7),
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.4, _RULE),
        ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))

    note = view.get("note") or ""
    counts = Table([
        [Paragraph(f"Note : {_esc(note)}", st["small"]), ""],
        ["No.of Items:", str(view.get("item_count") or 0)],
        ["No.of Units:", _qty(view.get("unit_count"))],
        ["(-/+)Adjust:", _n(view.get("adjust_amt"))],
        ["Rounding   :", _n(view.get("rounding_amt"))],
    ], colWidths=[width * 0.1, width * 0.1])
    counts.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), "Helvetica", 7),
                                ("SPAN", (0, 0), (1, 0)),
                                ("TOPPADDING", (0, 0), (-1, -1), 1),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))

    disc = Decimal(str(view.get("discount_pct") or 0))
    totals = Table([
        ["SubTotal", ":", _n(view.get("sub_total"))],
        ["Less Disc", ":", f"{_n(view.get('discount_amt'))}  ({_pct(disc)}%)"],
        ["GST Amt", ":", _n(view.get("gst_total"))],
    ], colWidths=[width * 0.08, width * 0.02, width * 0.12])
    totals.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), "Helvetica", 7.5),
                                ("ALIGN", (2, 0), (2, -1), "RIGHT"),
                                ("TOPPADDING", (0, 0), (-1, -1), 1),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))

    footer = Table([[slabs, counts, totals]],
                   colWidths=[width * 0.36, width * 0.32, width * 0.32])
    footer.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, _RULE),
                                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("TOPPADDING", (0, 0), (-1, -1), 4)]))
    out.append(footer)

    words = Paragraph(f"<b>{_esc(view.get('amount_in_words') or '')}</b>", st["base"])
    net = Table([[words, Paragraph("NET PAYABLE:", st["right"]),
                  Paragraph(_n(view.get("net_payable")), st["big"])]],
                colWidths=[width * 0.62, width * 0.2, width * 0.18])
    net.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, _RULE),
                             ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                             ("TOPPADDING", (0, 0), (-1, -1), 4),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    out.append(net)

    signer = seller.get("name") or ""
    sign = Table([[Paragraph(f"IRN NO : {_esc(view.get('irn_no') or '')}", st["base"]),
                   Paragraph(f"For <b>{_esc(signer)}</b><br/><br/><br/>Authorised Signatory",
                             st["right"])]],
                 colWidths=[width * 0.6, width * 0.4])
    sign.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, _RULE),
                              ("VALIGN", (0, 0), (-1, -1), "TOP"),
                              ("TOPPADDING", (0, 0), (-1, -1), 4),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    out.append(sign)
    approved = view.get("approved_by_name")
    if approved:
        out.append(Spacer(1, 1.5 * mm))
        out.append(Paragraph(f"Approved by {_esc(approved)} on {_date(view.get('approved_at'))}"
                             f" · Prepared by {_esc(view.get('created_by_name') or '')}",
                             st["muted"]))
    return out


# --------------------------------------------------------------------------- #
# Excel
# --------------------------------------------------------------------------- #

def build_xlsx(view: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    igst = _is_igst(view)
    seller, buyer = view.get("seller") or {}, view.get("buyer") or {}
    wb = Workbook()
    ws = wb.active
    ws.title = (view.get("invoice_no") or "Invoice")[:31].replace("/", "-")
    bold = Font(bold=True)
    thin = Side(style="thin", color="9CA3AF")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="EEF2F7")
    money_fmt = "#,##0.00"

    heads = (["Product Name", "Pack", "O.MRP", "HSNCODE", "Batch No", "Exp", "Qty", "Rate",
              "Taxable Amt"]
             + (["IGST %", "IGST T.Amt"] if igst else
                ["CGST %", "CGST T.Amt", "SGST %", "SGST T.Amt"])
             + ["Total Amt"])
    last_col = len(heads)

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col)
    ws.cell(1, 1, "GST INVOICE").font = Font(bold=True, size=14)
    ws.cell(1, 1).alignment = Alignment(horizontal="center")
    banner = _status_banner(view)
    ws.cell(2, 1, banner or "ORIGINAL/DUPLICATE/TRIPLICATE").font = Font(
        bold=True, color="B45309" if banner else "6B7280")

    row = 4
    ws.cell(row, 1, "FROM").font = Font(bold=True, color="6B7280")
    ws.cell(row, 5, "TO").font = Font(bold=True, color="6B7280")
    ws.cell(row, 9, "Inv No").font = bold
    ws.cell(row, 10, view.get("invoice_no") or "(on submit)")
    party_rows = [
        ("name", "{}"), ("address", "{}"), ("phone", "Phone No: {}"),
        ("dl_no", "DL No: {}"), ("gstin", "GSTIN: {}"), ("pan", "Pan No: {}"),
    ]
    facts = [("Inv Date", _date(view.get("invoice_date"))),
             ("Type", view.get("invoice_type") or ""),
             ("Transport", view.get("transport") or ""),
             ("Vehicle No", view.get("vehicle_no") or ""),
             ("Ack No", view.get("ack_no") or ""),
             ("Issue No", view.get("issue_no") or "")]
    for i, (key, fmt) in enumerate(party_rows, start=1):
        if seller.get(key):
            ws.cell(row + i, 1, fmt.format(seller[key]).replace("\n", ", "))
        if buyer.get(key):
            ws.cell(row + i, 5, fmt.format(buyer[key]).replace("\n", ", "))
        if i - 1 < len(facts):
            ws.cell(row + i, 9, facts[i - 1][0]).font = bold
            ws.cell(row + i, 10, facts[i - 1][1])
    ws.cell(row + 1, 1).font = bold
    ws.cell(row + 1, 5).font = bold

    row += len(party_rows) + 2
    for col, title in enumerate(heads, start=1):
        cell = ws.cell(row, col, title)
        cell.font = bold
        cell.fill = head_fill
        cell.border = box
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    first_line = row + 1
    for ln in view.get("lines") or []:
        row += 1
        values = [ln.get("item_name"), ln.get("pack"), _num(ln.get("mrp")), ln.get("hsn_code"),
                  ln.get("batch_no"), _exp(ln.get("expiry_date")), _num(ln.get("qty")),
                  _num(ln.get("rate")), _num(ln.get("taxable_amt"))]
        values += ([_num(ln.get("igst_pct")), _num(ln.get("igst_amt"))] if igst else
                   [_num(ln.get("cgst_pct")), _num(ln.get("cgst_amt")),
                    _num(ln.get("sgst_pct")), _num(ln.get("sgst_amt"))])
        values.append(_num(ln.get("total_amt")))
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row, col, value)
            cell.border = box
            if col in (3, 8, 9) or col >= 10 and (col - 10) % 2 == 1 or col == last_col:
                cell.number_format = money_fmt
    if row >= first_line:
        row += 1
        ws.cell(row, 1, "Total").font = bold
        for col in [7, 9] + list(range(11, last_col + 1, 2)) + [last_col]:
            letter = get_column_letter(col)
            cell = ws.cell(row, col, f"=SUM({letter}{first_line}:{letter}{row - 1})")
            cell.font = bold
            cell.number_format = money_fmt if col != 7 else "General"

    row += 2
    ws.cell(row, 1, "Tax slab").font = bold
    ws.cell(row, 2, "Taxable VALUE").font = bold
    tax_titles = ["IGST AMT"] if igst else ["CGST AMT", "SGST AMT"]
    for i, title in enumerate(tax_titles):
        ws.cell(row, 3 + i, title).font = bold
    for slab in view.get("slabs") or []:
        row += 1
        ws.cell(row, 1, f"{_pct(slab.get('rate'))}%")
        ws.cell(row, 2, _num(slab.get("taxable"))).number_format = money_fmt
        amounts = [slab.get("igst")] if igst else [slab.get("cgst"), slab.get("sgst")]
        for i, amount in enumerate(amounts):
            ws.cell(row, 3 + i, _num(amount)).number_format = money_fmt

    totals_row = row - len(view.get("slabs") or [])
    summary = [
        ("No.of Items", view.get("item_count")), ("No.of Units", _num(view.get("unit_count"))),
        ("(-/+) Adjust", _num(view.get("adjust_amt"))),
        ("Rounding", _num(view.get("rounding_amt"))),
        ("SubTotal", _num(view.get("sub_total"))),
        (f"Less Disc ({_pct(view.get('discount_pct'))}%)", _num(view.get("discount_amt"))),
        ("GST Amt", _num(view.get("gst_total"))),
        ("NET PAYABLE", _num(view.get("net_payable"))),
    ]
    for i, (label, value) in enumerate(summary):
        ws.cell(totals_row + i, last_col - 2, label).font = bold
        cell = ws.cell(totals_row + i, last_col, value)
        if i >= 2:
            cell.number_format = money_fmt
    ws.cell(totals_row + len(summary) - 1, last_col).font = Font(bold=True, size=12)

    row = max(row, totals_row + len(summary)) + 2
    ws.cell(row, 1, view.get("amount_in_words") or "").font = bold
    ws.cell(row + 1, 1, f"Note : {view.get('note') or ''}")
    ws.cell(row + 2, 1, f"IRN NO : {view.get('irn_no') or ''}")
    ws.cell(row + 3, last_col - 2, f"For {seller.get('name') or ''}").font = bold

    widths = [34, 10, 10, 11, 14, 9, 8, 11, 13] + ([8, 12] if igst else [8, 12, 8, 12]) + [13]
    for col, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = ws.cell(first_line, 1)
    ws.print_options.horizontalCentered = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _num(value):
    if value is None or value == "":
        return None
    number = Decimal(str(value))
    return float(number)
