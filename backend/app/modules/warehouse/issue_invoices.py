"""Invoices for material issues (2026-12-10) — Warehouse > Invoices.

A GST invoice for ONE posted material issue, in the layout of the paper bill it
replaces (TR00309): Product Name, Pack, O.MRP, HSNCODE, Batch No, Exp, Qty, Rate,
Taxable Amt, CGST/SGST (or IGST) %, T.Amt, Total Amt, the 0/5/12/18/28 summary, and
SubTotal / Less Disc / GST Amt / NET PAYABLE.

What it is, and what it is NOT:

* It sits BESIDE the issue. The issue -> outward QC -> consignment -> dispatch ->
  acknowledgement flow never reads it and never waits for it. It moves no stock and
  writes no `stk_ledger` row.
* Prices come from each line's BATCH (`stk_batches.rate`, set at GRN), else the
  item's purchase price, and can be edited until the invoice is submitted. GST % is
  the HSN master's rate, split half/half (CGST + SGST) or taken whole (IGST), and can
  be edited too.
* The server computes every figure (`invoice_math`). A client sends rates and
  percentages, never a total.
* One live invoice per issue (`LIVE_INVOICE_STATUSES`). Submitting draws the number
  (series `issue_invoice`, default `TR00001`) and puts it on the ISSUE_INVOICE
  ladder; with none configured, one holder of `issue_invoice.approve` other than the
  raiser signs. APPROVED is terminal and read-only everywhere.
* The receiving site sees APPROVED invoices, read-only, on its Acknowledgement screen
  (`for_acknowledgement`) — only logins holding `issue_invoice.view`.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.core.exceptions import NotFoundError, PermissionError_, ValidationError
from app.core.pagination import PageParams
from app.modules.inventory import service as inv_service
from app.modules.warehouse import invoice_math as im
from app.modules.warehouse import models as m
from app.modules.warehouse.enums import (
    LIVE_INVOICE_STATUSES, InvoiceTaxMode, IssueInvoiceStatus, IssueStatus,
)
from app.platform.rbac import permissions as perms
from app.platform.rbac.service import get_user_permissions
from app.platform.settings.service import get_company_letterhead, write_audit
from app.platform.workflow import engine
from app.shared.enums import ApprovalAction, AuditAction, DocType, InstanceStatus
from app.shared.models.base import utcnow
from app.shared.models.master import HsnCode, Item
from app.shared.models.warehouse import Warehouse, WarehouseAddress
from app.shared.numbering import next_number, peek_next_number
from app.shared.scope import scope_condition

DOC = DocType.ISSUE_INVOICE.value
SERIES = "issue_invoice"
S = IssueInvoiceStatus
EDITABLE = (S.DRAFT.value, S.RETURNED.value)
PARTY_FIELDS = ("name", "address", "phone", "dl_no", "gstin", "pan", "state")
#: Issue statuses an invoice can be raised on: posted, and not undone.
_INVOICEABLE_ISSUE = (IssueStatus.ISSUED.value, IssueStatus.DISPATCHED.value,
                      IssueStatus.ACKNOWLEDGED.value,
                      IssueStatus.PARTIALLY_RETURNED.value)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def _clean(value) -> str | None:
    text = (str(value).strip() if value is not None else "")
    return text or None


def pan_from_gstin(gstin: str | None) -> str | None:
    """A GSTIN carries the PAN at characters 3-12: 37AADCB5486B1ZR -> AADCB5486B."""
    g = (gstin or "").strip().upper()
    return g[2:12] if len(g) == 15 else None


def _party(raw: dict | None) -> dict:
    raw = raw or {}
    out = {k: _clean(raw.get(k)) for k in PARTY_FIELDS}
    if out["gstin"]:
        out["gstin"] = out["gstin"].upper()
    if out["pan"]:
        out["pan"] = out["pan"].upper()
    elif out["gstin"]:
        out["pan"] = pan_from_gstin(out["gstin"])
    return out


def suggest_tax_mode(seller: dict, buyer: dict) -> dict:
    """Same state -> CGST + SGST; across states -> IGST. Read off the GSTINs' state
    codes (their first two digits), else the address states. Only a suggestion: the
    person creating the invoice chooses, and may change it on the form."""
    s_code = (seller.get("gstin") or "")[:2]
    b_code = (buyer.get("gstin") or "")[:2]
    if s_code.isdigit() and b_code.isdigit():
        same = s_code == b_code
        return {"tax_mode": InvoiceTaxMode.CGST_SGST.value if same else InvoiceTaxMode.IGST.value,
                "reason": (f"Both GSTINs start with {s_code} — same state" if same else
                           f"GSTINs start with {s_code} and {b_code} — different states")}
    s_state = (seller.get("state") or "").strip().lower()
    b_state = (buyer.get("state") or "").strip().lower()
    if s_state and b_state:
        same = s_state == b_state
        return {"tax_mode": InvoiceTaxMode.CGST_SGST.value if same else InvoiceTaxMode.IGST.value,
                "reason": (f"Both addresses are in {seller['state']}" if same else
                           f"{seller['state']} to {buyer['state']} — different states")}
    return {"tax_mode": InvoiceTaxMode.CGST_SGST.value,
            "reason": "No GSTIN or state for one side — assumed same state. Please check."}


def _pack_text(line: m.MaterialIssueLine) -> str | None:
    """What the Pack column says: the hierarchy the pick was stated in ("Strip of
    15"), else the unit ("TAB")."""
    for entry in (line.pack_breakdown or []):
        name = entry.get("hierarchy") if isinstance(entry, dict) else None
        if name:
            return str(name)[:100]
    return line.uom_code


def _destination_name_sql():
    """One expression for "where is this issue going", usable in WHERE and in the
    filter list, so the dropdown offers exactly what the filter matches."""
    from app.modules.indents.models import Indent
    from app.modules.inventory.models import StockTransferOrder

    dest = aliased(Warehouse)
    sto_wh = aliased(Warehouse)
    issue = m.MaterialIssue
    sto_name = (select(sto_wh.name)
                .join(StockTransferOrder, StockTransferOrder.to_warehouse_id == sto_wh.id)
                .where(StockTransferOrder.issue_id == func.coalesce(issue.parent_issue_id,
                                                                     issue.id))
                .correlate(issue).limit(1).scalar_subquery())
    indent_office = (select(Indent.office_name).where(Indent.id == issue.indent_id)
                     .correlate(issue).limit(1).scalar_subquery())
    dest_name = (select(dest.name).where(dest.id == issue.destination_warehouse_id)
                 .correlate(issue).limit(1).scalar_subquery())
    return func.coalesce(dest_name, sto_name, indent_office, issue.department_name,
                         issue.issued_to_name)


async def _destination(db: AsyncSession, issue: m.MaterialIssue) -> tuple[str, str, Warehouse | None]:
    """(key, name, point) for the buyer block. The point, when there is one, gives
    the address and phone."""
    from app.modules.indents.models import Indent
    from app.modules.inventory.models import StockTransferOrder

    point = None
    if issue.destination_warehouse_id:
        point = await db.get(Warehouse, issue.destination_warehouse_id)
    if point is None:
        to_id = await db.scalar(
            select(StockTransferOrder.to_warehouse_id)
            .where(StockTransferOrder.issue_id == (issue.parent_issue_id or issue.id))
            .limit(1))
        point = await db.get(Warehouse, to_id) if to_id else None
    if point is not None:
        return f"WH:{point.id}", point.name, point
    if issue.indent_id:
        indent = await db.get(Indent, issue.indent_id)
        if indent is not None and indent.office_name:
            return f"OFFICE:{indent.office_id or indent.office_name}", indent.office_name, None
    name = issue.department_name or issue.issued_to_name or "—"
    return f"NAME:{name}"[:80], name, None


async def _address_of(db: AsyncSession, point: Warehouse | None) -> tuple[str | None, str | None, str | None]:
    """(address text, phone, state) of a point's default shipping address."""
    if point is None:
        return None, None, None
    row = (await db.execute(
        select(WarehouseAddress)
        .where(WarehouseAddress.warehouse_id == point.id, WarehouseAddress.is_active.is_(True))
        .order_by(WarehouseAddress.is_default.desc(), WarehouseAddress.id).limit(1)
    )).scalars().first()
    if row is None:
        return point.address, None, None
    place = ", ".join(p for p in (" – ".join(p for p in (row.city, row.pincode) if p),
                                  row.state) if p)
    text = "\n".join(p for p in (row.address.strip(), place) if p)
    return text, row.contact_phone, row.state


async def _remembered(db: AsyncSession, column, value) -> m.IssueInvoice | None:
    """The newest earlier invoice sharing a seller warehouse / a destination — the
    DL No, GSTIN and PAN typed on it are offered again, never re-asked."""
    if value is None:
        return None
    return (await db.execute(
        select(m.IssueInvoice).where(column == value,
                                     m.IssueInvoice.status != S.CANCELLED.value)
        .order_by(m.IssueInvoice.id.desc()).limit(1)
    )).scalars().first()


def _fill_blanks(target: dict, source: dict | None) -> dict:
    for key, value in (source or {}).items():
        if key in PARTY_FIELDS and not target.get(key) and value:
            target[key] = value
    return target


# --------------------------------------------------------------------------- #
# The issue and its lines, as the invoice sees them
# --------------------------------------------------------------------------- #

async def _load_issue(db: AsyncSession, issue_id: int, *, lock: bool = False) -> m.MaterialIssue:
    stmt = (select(m.MaterialIssue).options(selectinload(m.MaterialIssue.items))
            .where(m.MaterialIssue.id == issue_id))
    if lock:
        stmt = stmt.with_for_update()
    issue = (await db.execute(stmt)).scalar_one_or_none()
    if issue is None:
        raise NotFoundError(f"Material issue {issue_id} not found")
    return issue


def _assert_invoiceable(issue: m.MaterialIssue) -> None:
    if issue.direction != "OUT":
        raise ValidationError(f"{issue.issue_no} is a return, not an issue — nothing to invoice")
    if not issue.is_stock_posted or issue.status not in _INVOICEABLE_ISSUE:
        raise ValidationError(
            f"{issue.issue_no} is {issue.status.replace('_', ' ').lower()}. An invoice is "
            "raised once the issue is posted — the batches and quantities are final then.")


async def _live_invoice(db: AsyncSession, issue_id: int) -> m.IssueInvoice | None:
    return (await db.execute(
        select(m.IssueInvoice)
        .where(m.IssueInvoice.issue_id == issue_id,
               m.IssueInvoice.status.in_(LIVE_INVOICE_STATUSES))
        .order_by(m.IssueInvoice.id.desc()).limit(1)
    )).scalars().first()


async def source_lines(db: AsyncSession, issue: m.MaterialIssue) -> list[dict]:
    """One row per item + batch, quantities summed over the picks that serve it, with
    where its price and tax come from. `base_rate` is WITHOUT tax."""
    groups: "OrderedDict[str, dict]" = OrderedDict()
    for line in sorted(issue.items, key=lambda x: (x.line_no or 0, x.id or 0)):
        qty = Decimal(str(line.issued_qty or 0))
        if qty <= 0:
            continue
        key = f"{line.item_id}:{line.batch_id or line.batch_no or 0}"
        group = groups.get(key)
        if group is None:
            group = groups[key] = {
                "key": key, "item_id": line.item_id, "item_code": line.item_code,
                "item_name": line.item_name, "pack": _pack_text(line),
                "batch_id": line.batch_id, "batch_no": line.batch_no,
                "expiry_date": line.expiry_date, "qty": Decimal("0"),
                "issue_item_ids": [], "issue_rate": line.rate,
            }
        group["qty"] += qty
        group["issue_item_ids"].append(line.id)
    if not groups:
        return []

    item_ids = {g["item_id"] for g in groups.values()}
    batch_ids = {g["batch_id"] for g in groups.values() if g["batch_id"]}
    items = {row.id: row for row in (await db.execute(
        select(Item).where(Item.id.in_(item_ids)))).scalars()}
    batches = {row.id: row for row in (await db.execute(
        select(m.Batch).where(m.Batch.id.in_(batch_ids)))).scalars()} if batch_ids else {}
    hsn_ids = {it.hsn_id for it in items.values() if it.hsn_id}
    hsns = {row.id: row for row in (await db.execute(
        select(HsnCode).where(HsnCode.id.in_(hsn_ids)))).scalars()} if hsn_ids else {}

    out = []
    for group in groups.values():
        item = items.get(group["item_id"])
        batch = batches.get(group["batch_id"]) if group["batch_id"] else None
        hsn = hsns.get(item.hsn_id) if item is not None and item.hsn_id else None
        if batch is not None and batch.rate:
            base, source = Decimal(str(batch.rate)), "BATCH"
        elif item is not None and item.purchase_price:
            base, source = Decimal(str(item.purchase_price)), "ITEM_PRICE"
        elif group["issue_rate"]:
            base, source = Decimal(str(group["issue_rate"])), "ISSUE"
        else:
            base, source = Decimal("0"), "NONE"
        if hsn is not None:
            gst = Decimal(str(hsn.gst_rate or 0))
        elif item is not None and item.tax_percent is not None:
            gst = Decimal(str(item.tax_percent))
        else:
            gst = Decimal("0")
        mrp = Decimal(str(item.mrp)) if item is not None and item.mrp else None
        out.append({
            "key": group["key"], "issue_item_ids": group["issue_item_ids"],
            "item_id": group["item_id"],
            "item_code": group["item_code"] or getattr(item, "code", None),
            "item_name": group["item_name"] or getattr(item, "name", None),
            "pack": group["pack"], "mrp": mrp,
            "hsn_code": (hsn.code if hsn is not None else getattr(item, "hsn_code", None)),
            "batch_id": group["batch_id"], "batch_no": group["batch_no"],
            "expiry_date": group["expiry_date"] or getattr(batch, "expiry_date", None),
            "qty": group["qty"], "base_rate": im.money(base), "rate_source": source,
            "gst_pct": gst,
        })
    return out


def _source_rate(line: dict, rate_includes_tax: bool) -> Decimal:
    base = Decimal(str(line["base_rate"]))
    if not rate_includes_tax:
        return im.money(base)
    return im.money(base * (1 + Decimal(str(line["gst_pct"])) / 100))


# --------------------------------------------------------------------------- #
# Prefill — what the form opens on
# --------------------------------------------------------------------------- #

async def _parties(db: AsyncSession, issue: m.MaterialIssue) -> tuple[dict, dict, str, str]:
    company = await get_company_letterhead(db)
    source = await db.get(Warehouse, issue.warehouse_id) if issue.warehouse_id else None
    s_address, s_phone, s_state = await _address_of(db, source)
    seller = _party({
        "name": company.legal_name or company.name,
        "address": s_address or company.address,
        "phone": company.phone or s_phone,
        "gstin": company.gstin, "state": s_state,
    })
    previous = await _remembered(db, m.IssueInvoice.warehouse_id, issue.warehouse_id)
    _fill_blanks(seller, previous.seller if previous else None)

    key, name, point = await _destination(db, issue)
    b_address, b_phone, b_state = await _address_of(db, point)
    buyer = _party({"name": name, "address": b_address, "phone": b_phone,
                    "state": b_state})
    previous = await _remembered(db, m.IssueInvoice.destination_key, key)
    _fill_blanks(buyer, previous.buyer if previous else None)
    return seller, buyer, key, name


async def draft_for_issue(db: AsyncSession, issue_id: int, user) -> dict:
    """Everything the form needs to open on: both parties, every line priced off its
    batch, the suggested tax mode and why, and the number it will most likely take.
    Nothing is saved. An issue that already has a live invoice answers with it."""
    await _assert_visible_issue(db, issue_id, user)
    issue = await _load_issue(db, issue_id)
    existing = await _live_invoice(db, issue.id)
    if existing is not None:
        return {"existing_invoice_id": existing.id,
                "existing_invoice_no": existing.invoice_no,
                "existing_status": existing.status}
    _assert_invoiceable(issue)
    seller, buyer, key, name = await _parties(db, issue)
    lines = await source_lines(db, issue)
    if not lines:
        raise ValidationError(f"{issue.issue_no} issued nothing — there is nothing to invoice")
    try:
        number = await peek_next_number(db, SERIES)
    except Exception:  # a preview must never fail the form
        number = None
    return {
        "existing_invoice_id": None,
        "issue": _issue_summary(issue, name),
        "seller": seller, "buyer": buyer, "destination_key": key,
        "suggestion": suggest_tax_mode(seller, buyer),
        "next_number": number,
        "invoice_date": date.today(),
        "lines": lines,
    }


def _issue_summary(issue: m.MaterialIssue, destination: str | None) -> dict:
    return {
        "id": issue.id, "issue_no": issue.issue_no, "issue_date": issue.issue_date,
        "indent_no": issue.indent_no, "project_name": issue.project_name,
        "warehouse_name": issue.warehouse_name, "destination_name": destination,
        "status": issue.status, "vehicle_number": issue.vehicle_number,
        "total_items": issue.total_items, "total_qty": issue.total_qty,
    }


# --------------------------------------------------------------------------- #
# Price — the one place figures are made
# --------------------------------------------------------------------------- #

def _check_inputs(data) -> None:
    if data.tax_mode not in (InvoiceTaxMode.CGST_SGST.value, InvoiceTaxMode.IGST.value):
        raise ValidationError("Choose how tax is charged: CGST + SGST, or IGST")
    disc = Decimal(str(data.discount_pct or 0))
    if disc < 0 or disc > 100:
        raise ValidationError("Discount must be between 0% and 100%")
    if not data.invoice_date:
        raise ValidationError("Give the invoice a date")
    if data.invoice_date > date.today() + timedelta(days=1):
        raise ValidationError("The invoice date cannot be in the future")
    if not _clean((data.buyer or {}).get("name")):
        raise ValidationError("Say who the invoice is to (the buyer's name)")


async def _price(db: AsyncSession, invoice: m.IssueInvoice, issue: m.MaterialIssue, data) -> None:
    """Rebuild every line from the ISSUE (item, batch, quantity are never the
    client's) with the client's rate / GST % / MRP, then the totals."""
    sources = await source_lines(db, issue)
    if not sources:
        raise ValidationError(f"{issue.issue_no} issued nothing — there is nothing to invoice")
    given = {}
    for line in data.lines or []:
        if line.key in given:
            raise ValidationError("The same line is on the invoice twice")
        given[line.key] = line
    unknown = set(given) - {s["key"] for s in sources}
    if unknown:
        raise ValidationError(
            "The issue has changed since this invoice was opened — reload it and price it again")

    priced = []
    invoice.items.clear()
    for number, src in enumerate(sources, start=1):
        sent = given.get(src["key"])
        default_rate = _source_rate(src, data.rate_includes_tax)
        rate = Decimal(str(sent.rate)) if sent is not None and sent.rate is not None else default_rate
        gst = Decimal(str(sent.gst_pct)) if sent is not None and sent.gst_pct is not None \
            else Decimal(str(src["gst_pct"]))
        if rate < 0:
            raise ValidationError(f"{src['item_name']}: the rate cannot be negative")
        if gst < 0 or gst > 100:
            raise ValidationError(f"{src['item_name']}: GST must be between 0% and 100%")
        mrp = sent.mrp if sent is not None and sent.mrp is not None else src["mrp"]
        out = im.price_line(im.LineIn(src["qty"], rate, gst), tax_mode=data.tax_mode,
                            rate_includes_tax=data.rate_includes_tax)
        priced.append(out)
        source = "EDITED" if im.money(rate) != default_rate else src["rate_source"]
        invoice.items.append(m.IssueInvoiceItem(
            line_no=number, issue_item_ids=src["issue_item_ids"], item_id=src["item_id"],
            item_code=src["item_code"], item_name=src["item_name"], pack=src["pack"],
            mrp=mrp, hsn_code=src["hsn_code"], batch_id=src["batch_id"],
            batch_no=src["batch_no"], expiry_date=src["expiry_date"], qty=src["qty"],
            rate=rate, rate_source=source, gst_pct=gst,
            taxable_amt=out.taxable_amt, cgst_pct=out.cgst_pct, cgst_amt=out.cgst_amt,
            sgst_pct=out.sgst_pct, sgst_amt=out.sgst_amt, igst_pct=out.igst_pct,
            igst_amt=out.igst_amt, total_amt=out.total_amt,
        ))
    totals = im.totals(priced, tax_mode=data.tax_mode, discount_pct=data.discount_pct or 0,
                       adjust_amt=data.adjust_amt or 0, round_off=bool(data.round_off))
    invoice.sub_total = totals.sub_total
    invoice.discount_amt = totals.discount_amt
    invoice.taxable_total = totals.taxable_total
    invoice.gst_total = totals.gst_total
    invoice.adjust_amt = totals.adjust_amt
    invoice.rounding_amt = totals.rounding_amt
    invoice.net_payable = totals.net_payable
    invoice.item_count = totals.item_count
    invoice.unit_count = totals.unit_count
    invoice.slabs = [{k: str(v) for k, v in slab.items()} for slab in totals.slabs]


def _apply_header(invoice: m.IssueInvoice, data) -> None:
    invoice.invoice_date = data.invoice_date
    invoice.tax_mode = data.tax_mode
    invoice.rate_includes_tax = bool(data.rate_includes_tax)
    invoice.invoice_type = (_clean(data.invoice_type) or "Credit")[:20]
    invoice.round_off = bool(data.round_off)
    invoice.discount_pct = Decimal(str(data.discount_pct or 0))
    invoice.seller = _party(data.seller)
    invoice.buyer = _party(data.buyer)
    invoice.transport = (_clean(data.transport) or None)
    invoice.vehicle_no = (_clean(data.vehicle_no) or None)
    invoice.ack_no = (_clean(data.ack_no) or None)
    invoice.irn_no = (_clean(data.irn_no) or None)
    invoice.note = (_clean(data.note) or None)


# --------------------------------------------------------------------------- #
# Write
# --------------------------------------------------------------------------- #

async def create_invoice(db: AsyncSession, data, user) -> dict:
    _check_inputs(data)
    await _assert_visible_issue(db, data.issue_id, user)
    issue = await _load_issue(db, data.issue_id, lock=True)
    _assert_invoiceable(issue)
    existing = await _live_invoice(db, issue.id)
    if existing is not None:
        raise ValidationError(
            f"{issue.issue_no} already has invoice {existing.invoice_no or 'draft'} "
            f"({existing.status.replace('_', ' ').lower()}). Open that one instead.")
    key, name, _point = await _destination(db, issue)
    invoice = m.IssueInvoice(
        issue_id=issue.id, issue_no=issue.issue_no, indent_id=issue.indent_id,
        indent_no=issue.indent_no, warehouse_id=issue.warehouse_id,
        warehouse_name=issue.warehouse_name, project_id=issue.project_id,
        project_name=issue.project_name, destination_key=key, destination_name=name,
        status=S.DRAFT.value, created_by_id=getattr(user, "id", None),
        created_by_name=getattr(user, "full_name", None),
    )
    _apply_header(invoice, data)
    await _price(db, invoice, issue, data)
    db.add(invoice)
    await db.flush()
    await write_audit(db, entity="out_issue_invoices", entity_id=invoice.id,
                      entity_no=issue.issue_no, action=AuditAction.CREATE, actor=user,
                      after={"status": invoice.status, "net_payable": str(invoice.net_payable),
                             "tax_mode": invoice.tax_mode},
                      summary=f"Invoice drafted for {issue.issue_no}")
    if data.submit:
        return await _submit(db, invoice, user)
    await db.commit()
    return await get_invoice(db, invoice.id, user)


async def _locked(db: AsyncSession, invoice_id: int) -> m.IssueInvoice:
    invoice = (await db.execute(
        select(m.IssueInvoice).options(selectinload(m.IssueInvoice.items))
        .where(m.IssueInvoice.id == invoice_id).with_for_update()
    )).scalar_one_or_none()
    if invoice is None:
        raise NotFoundError(f"Invoice {invoice_id} not found")
    return invoice


async def update_invoice(db: AsyncSession, invoice_id: int, data, user) -> dict:
    _check_inputs(data)
    invoice = await _locked(db, invoice_id)
    if invoice.status not in EDITABLE:
        raise ValidationError(
            f"{invoice.invoice_no or 'This invoice'} is {invoice.status.replace('_', ' ').lower()} "
            "— its prices are fixed")
    issue = await _load_issue(db, invoice.issue_id)
    before = {"net_payable": str(invoice.net_payable), "tax_mode": invoice.tax_mode}
    _apply_header(invoice, data)
    await _price(db, invoice, issue, data)
    await db.flush()
    await write_audit(db, entity="out_issue_invoices", entity_id=invoice.id,
                      entity_no=invoice.invoice_no or invoice.issue_no,
                      action=AuditAction.UPDATE, actor=user, before=before,
                      after={"net_payable": str(invoice.net_payable),
                             "tax_mode": invoice.tax_mode},
                      summary="Invoice edited")
    if data.submit:
        return await _submit(db, invoice, user)
    await db.commit()
    return await get_invoice(db, invoice.id, user)


async def _ladder_for(db: AsyncSession, invoice: m.IssueInvoice, user):
    from app.platform.workflow import ladder as wf_ladder

    position_id = getattr(user, "active_position_id", None)
    project_id = invoice.project_id
    if project_id is None:
        project_id, _name = await wf_ladder.project_for(db, position_id, user)
    role = await wf_ladder.role_of_position(db, position_id)
    return await wf_ladder.find_ladder(db, project_id, DOC, role)


def _mark_approved(invoice: m.IssueInvoice, user) -> None:
    invoice.status = S.APPROVED.value
    invoice.approved_by_id = getattr(user, "id", None)
    invoice.approved_by_name = getattr(user, "full_name", None)
    invoice.approved_at = utcnow()
    invoice.current_approver_name = None


async def _submit(db: AsyncSession, invoice: m.IssueInvoice, user) -> dict:
    if invoice.status not in EDITABLE:
        raise ValidationError(f"{invoice.invoice_no or 'This invoice'} is already submitted")
    if not invoice.items:
        raise ValidationError("An invoice needs at least one line")
    priceless = [it.item_name for it in invoice.items if not it.rate or it.rate <= 0]
    if priceless:
        raise ValidationError(
            f"Give a rate for {', '.join(priceless[:3])}"
            + (f" and {len(priceless) - 3} more" if len(priceless) > 3 else "")
            + " — no price was found for it")
    if not invoice.invoice_no:
        invoice.invoice_no = await next_number(db, SERIES)
    invoice.status = S.PENDING_APPROVAL.value
    invoice.submitted_at = utcnow()
    invoice.decision_note = None
    outcome = "for approval"
    if await _ladder_for(db, invoice, user) is not None:
        instance = await engine.start(db, DOC, invoice.id, {
            "doc_no": invoice.invoice_no,
            "doc_summary": (f"Invoice {invoice.invoice_no} for {invoice.issue_no} — "
                            f"₹{invoice.net_payable} to {invoice.destination_name}"),
            "requester_position_id": getattr(user, "active_position_id", None),
            "warehouse_id": invoice.warehouse_id,
            "project_id": invoice.project_id,
            "amount": float(invoice.net_payable or 0),
        }, user)
        if instance.status == InstanceStatus.APPROVED.value:
            _mark_approved(invoice, user)
            outcome = "and approved by its chain"
        else:
            invoice.current_approver_name = await engine.current_approver_label(
                db, DOC, invoice.id)
    else:
        invoice.current_approver_name = "Any invoice approver"
    await write_audit(db, entity="out_issue_invoices", entity_id=invoice.id,
                      entity_no=invoice.invoice_no, action=AuditAction.UPDATE, actor=user,
                      after={"status": invoice.status,
                             "net_payable": str(invoice.net_payable)},
                      summary=f"Invoice {invoice.invoice_no} submitted {outcome}")
    await db.commit()
    return await get_invoice(db, invoice.id, user)


async def submit_invoice(db: AsyncSession, invoice_id: int, user) -> dict:
    return await _submit(db, await _locked(db, invoice_id), user)


async def _can_act(db: AsyncSession, invoice: m.IssueInvoice, user) -> bool:
    if user is None or invoice.status != S.PENDING_APPROVAL.value:
        return False
    instance = await inv_service.engine_instance_for(db, DOC, invoice.id)
    if instance is not None and instance.status == InstanceStatus.IN_PROGRESS.value:
        return await engine.can_act_now(db, DOC, invoice.id, user)
    if await engine.is_workflow_admin(db, user):
        return True
    if getattr(user, "id", None) == invoice.created_by_id:
        return False
    granted = await get_user_permissions(db, user, getattr(user, "active_position_id", None))
    return perms.ISSUE_INVOICE_APPROVE in granted


async def act_on_invoice(db: AsyncSession, invoice_id: int, action: str, user,
                         remarks: str | None = None) -> dict:
    action = (action or "").upper()
    if action not in ("APPROVE", "RETURN", "REJECT"):
        raise ValidationError(f"Invalid action {action}")
    invoice = await _locked(db, invoice_id)
    if invoice.status != S.PENDING_APPROVAL.value:
        raise ValidationError(
            f"{invoice.invoice_no} is {invoice.status.replace('_', ' ').lower()}, "
            "there is nothing to decide")
    if action != "APPROVE" and not (remarks or "").strip():
        raise ValidationError("Say why — the raiser reads this to put it right")
    if not await _can_act(db, invoice, user):
        if getattr(user, "id", None) == invoice.created_by_id:
            raise PermissionError_(
                "You raised this invoice, so another approver has to decide it")
        raise PermissionError_("This invoice is not waiting on you")

    before = {"status": invoice.status}
    instance = await inv_service.engine_instance_for(db, DOC, invoice.id)
    on_engine = instance is not None and instance.status == InstanceStatus.IN_PROGRESS.value
    if action == "APPROVE":
        if on_engine:
            instance = await engine.act(db, DOC, invoice.id, ApprovalAction.APPROVED.value,
                                        user, remarks or "", {"doc_no": invoice.invoice_no})
            if instance.status == InstanceStatus.APPROVED.value:
                _mark_approved(invoice, user)
            else:
                invoice.current_approver_name = await engine.current_approver_label(
                    db, DOC, invoice.id)
        else:
            _mark_approved(invoice, user)
    elif action == "REJECT":
        if on_engine:
            await engine.act(db, DOC, invoice.id, ApprovalAction.REJECTED.value, user,
                             remarks or "", {"doc_no": invoice.invoice_no})
        invoice.status = S.REJECTED.value
        invoice.current_approver_name = None
    else:
        # Back to the RAISER to re-price, not one rung down the ladder: the engine's
        # own return goes to the previous approver, and on an invoice the person who
        # can correct a price is the one who set it. A fresh approval starts on resubmit.
        if on_engine:
            await engine.abandon(db, DOC, invoice.id, user, f"Returned: {remarks}")
        invoice.status = S.RETURNED.value
        invoice.current_approver_name = None
    if remarks:
        who = getattr(user, "full_name", None) or "approver"
        invoice.decision_note = f"{who}: {remarks.strip()}"[:500]
    await write_audit(db, entity="out_issue_invoices", entity_id=invoice.id,
                      entity_no=invoice.invoice_no, action=AuditAction.UPDATE, actor=user,
                      before=before, after={"status": invoice.status},
                      summary=f"Invoice {invoice.invoice_no} {invoice.status.lower()}")
    await db.commit()
    return await get_invoice(db, invoice.id, user)


async def cancel_invoice(db: AsyncSession, invoice_id: int, user, reason: str | None) -> dict:
    invoice = await _locked(db, invoice_id)
    if invoice.status not in EDITABLE:
        raise ValidationError(
            f"{invoice.invoice_no or 'This invoice'} is {invoice.status.replace('_', ' ').lower()}"
            " — only a draft or a returned invoice can be cancelled")
    if not (reason or "").strip():
        raise ValidationError("Say why the invoice is being cancelled")
    before = {"status": invoice.status}
    invoice.status = S.CANCELLED.value
    invoice.decision_note = f"Cancelled: {reason.strip()}"[:500]
    await write_audit(db, entity="out_issue_invoices", entity_id=invoice.id,
                      entity_no=invoice.invoice_no or invoice.issue_no,
                      action=AuditAction.UPDATE, actor=user, before=before,
                      after={"status": invoice.status}, summary="Invoice cancelled")
    await db.commit()
    return await get_invoice(db, invoice.id, user)


# --------------------------------------------------------------------------- #
# Read
# --------------------------------------------------------------------------- #

def invoice_view(invoice: m.IssueInvoice) -> dict:
    """The invoice as every screen and both downloads draw it."""
    lines = []
    for it in invoice.items:
        out = im.price_line(im.LineIn(it.qty, it.rate, it.gst_pct), tax_mode=invoice.tax_mode,
                            rate_includes_tax=invoice.rate_includes_tax)
        lines.append({
            "id": it.id, "line_no": it.line_no, "key": f"{it.item_id}:{it.batch_id or it.batch_no or 0}",
            "item_id": it.item_id, "item_code": it.item_code, "item_name": it.item_name,
            "pack": it.pack, "mrp": it.mrp, "hsn_code": it.hsn_code, "batch_id": it.batch_id,
            "batch_no": it.batch_no, "expiry_date": it.expiry_date, "qty": it.qty,
            "rate": it.rate, "rate_source": it.rate_source, "gst_pct": it.gst_pct,
            "base_rate": out.base_rate, "unit_tax": out.unit_tax,
            "taxable_amt": it.taxable_amt, "cgst_pct": it.cgst_pct, "cgst_amt": it.cgst_amt,
            "sgst_pct": it.sgst_pct, "sgst_amt": it.sgst_amt, "igst_pct": it.igst_pct,
            "igst_amt": it.igst_amt, "total_amt": it.total_amt,
        })
    return {
        "id": invoice.id, "invoice_no": invoice.invoice_no,
        "invoice_date": invoice.invoice_date, "status": invoice.status,
        "issue_id": invoice.issue_id, "issue_no": invoice.issue_no,
        "indent_id": invoice.indent_id, "indent_no": invoice.indent_no,
        "warehouse_id": invoice.warehouse_id, "warehouse_name": invoice.warehouse_name,
        "project_id": invoice.project_id, "project_name": invoice.project_name,
        "destination_key": invoice.destination_key,
        "destination_name": invoice.destination_name,
        "tax_mode": invoice.tax_mode, "rate_includes_tax": invoice.rate_includes_tax,
        "invoice_type": invoice.invoice_type, "round_off": invoice.round_off,
        "seller": invoice.seller or {}, "buyer": invoice.buyer or {},
        "transport": invoice.transport, "vehicle_no": invoice.vehicle_no,
        "ack_no": invoice.ack_no, "irn_no": invoice.irn_no, "note": invoice.note,
        "discount_pct": invoice.discount_pct, "adjust_amt": invoice.adjust_amt,
        "rounding_amt": invoice.rounding_amt, "sub_total": invoice.sub_total,
        "discount_amt": invoice.discount_amt, "taxable_total": invoice.taxable_total,
        "gst_total": invoice.gst_total, "net_payable": invoice.net_payable,
        "amount_in_words": im.amount_in_words(invoice.net_payable or 0),
        "item_count": invoice.item_count, "unit_count": invoice.unit_count,
        "slabs": invoice.slabs or [],
        "current_approver_name": invoice.current_approver_name,
        "submitted_at": invoice.submitted_at, "approved_by_name": invoice.approved_by_name,
        "approved_at": invoice.approved_at, "decision_note": invoice.decision_note,
        "created_by_name": invoice.created_by_name, "created_at": invoice.created_at,
        "updated_at": invoice.updated_at, "lines": lines,
    }


async def _load_invoice(db: AsyncSession, invoice_id: int) -> m.IssueInvoice:
    invoice = (await db.execute(
        select(m.IssueInvoice).options(selectinload(m.IssueInvoice.items))
        .where(m.IssueInvoice.id == invoice_id)
    )).scalar_one_or_none()
    if invoice is None:
        raise NotFoundError(f"Invoice {invoice_id} not found")
    return invoice


async def get_invoice(db: AsyncSession, invoice_id: int, user) -> dict:
    invoice = await _load_invoice(db, invoice_id)
    view = invoice_view(invoice)
    granted = await get_user_permissions(db, user, getattr(user, "active_position_id", None)) \
        if user is not None else set()
    admin = user is not None and await engine.is_workflow_admin(db, user)
    editable = invoice.status in EDITABLE
    issue = await db.get(m.MaterialIssue, invoice.issue_id)
    if issue is not None:
        view["issue"] = _issue_summary(issue, invoice.destination_name)
    if editable and issue is not None:
        # What each line would open on today — for "reset to batch rate" while it is
        # still being priced. Never read once submitted.
        loaded = await _load_issue(db, issue.id)
        view["source_lines"] = await source_lines(db, loaded)
    view.update({
        "can_edit": editable and (admin or perms.ISSUE_INVOICE_CREATE in granted),
        "can_submit": editable and (admin or perms.ISSUE_INVOICE_CREATE in granted),
        "can_cancel": editable and (admin or perms.ISSUE_INVOICE_CANCEL in granted),
        "can_act": await _can_act(db, invoice, user),
    })
    return view


async def approver_in_reach(db: AsyncSession, request, user) -> bool:
    """An approver opens the invoice from the inbox without the view code;
    `get_invoice` still decides what they can do with it."""
    invoice_id = request.path_params.get("invoice_id")
    if not invoice_id:
        return False
    return await engine.can_act_now(db, DOC, int(invoice_id), user)


async def _issue_scope(db: AsyncSession, user):
    return await scope_condition(
        db, user,
        warehouse_col=m.MaterialIssue.warehouse_id,
        warehouse_ids=await inv_service.warehouse_ids_for_user(db, user),
        owner_col=m.MaterialIssue.created_by_id,
        project_col=m.MaterialIssue.project_id,
    )


async def _assert_visible_issue(db: AsyncSession, issue_id: int, user) -> None:
    """The same reach the Invoices list has: an issue it would not list cannot be
    invoiced by typing its id."""
    found = await db.scalar(select(m.MaterialIssue.id).where(
        m.MaterialIssue.id == issue_id, await _issue_scope(db, user)))
    if found is None:
        if await db.get(m.MaterialIssue, issue_id) is None:
            raise NotFoundError(f"Material issue {issue_id} not found")
        raise PermissionError_("That issue is outside the warehouses you can see")


def _posted_issues():
    return and_(m.MaterialIssue.direction == "OUT",
                m.MaterialIssue.is_stock_posted.is_(True),
                m.MaterialIssue.status.in_(_INVOICEABLE_ISSUE))


#: The Invoices page's tabs. NOT_RAISED has no invoice in a live state.
INVOICE_FILTERS = ("NOT_RAISED", S.DRAFT.value, S.PENDING_APPROVAL.value,
                   S.RETURNED.value, S.APPROVED.value)


def _invoice_status_condition(status: str):
    live = exists().where(m.IssueInvoice.issue_id == m.MaterialIssue.id,
                          m.IssueInvoice.status.in_(LIVE_INVOICE_STATUSES))
    if status == "NOT_RAISED":
        return ~live
    return exists().where(m.IssueInvoice.issue_id == m.MaterialIssue.id,
                          m.IssueInvoice.status == status)


async def list_issues_for_invoicing(
    db: AsyncSession, params: PageParams, user, *, project_id: int | None = None,
    destination: str | None = None, invoice_status: str | None = None,
    search: str | None = None, date_from: date | None = None, date_to: date | None = None,
) -> dict:
    destination_sql = _destination_name_sql()
    base = select(m.MaterialIssue.id).where(_posted_issues(), await _issue_scope(db, user))
    if project_id:
        base = base.where(m.MaterialIssue.project_id == project_id)
    if destination:
        base = base.where(destination_sql == destination)
    if search and search.strip():
        like = f"%{search.strip()}%"
        base = base.where(or_(
            m.MaterialIssue.issue_no.like(like), m.MaterialIssue.indent_no.like(like),
            m.MaterialIssue.id.in_(select(m.IssueInvoice.issue_id)
                                   .where(m.IssueInvoice.invoice_no.like(like)))))
    if date_from:
        base = base.where(m.MaterialIssue.issue_date >= date_from)
    if date_to:
        base = base.where(m.MaterialIssue.issue_date <= date_to)

    counts = {}
    for key in INVOICE_FILTERS:
        counts[key] = await db.scalar(select(func.count()).select_from(
            base.where(_invoice_status_condition(key)).subquery())) or 0
    counts["ALL"] = await db.scalar(select(func.count()).select_from(base.subquery())) or 0

    stmt = base
    if invoice_status and invoice_status in INVOICE_FILTERS:
        stmt = stmt.where(_invoice_status_condition(invoice_status))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    ids = (await db.execute(stmt.order_by(m.MaterialIssue.id.desc())
                            .offset(params.offset).limit(params.size))).scalars().all()
    rows = []
    if ids:
        found = (await db.execute(
            select(m.MaterialIssue, destination_sql.label("destination"))
            .where(m.MaterialIssue.id.in_(ids)))).all()
        by_id = {issue.id: (issue, dest) for issue, dest in found}
        invoices: dict[int, m.IssueInvoice] = {}
        for inv in (await db.execute(
                select(m.IssueInvoice).where(m.IssueInvoice.issue_id.in_(ids))
                .order_by(m.IssueInvoice.id))).scalars():
            current = invoices.get(inv.issue_id)
            # The live one wins over a cancelled / rejected predecessor.
            if current is None or inv.status in LIVE_INVOICE_STATUSES \
                    or current.status not in LIVE_INVOICE_STATUSES:
                invoices[inv.issue_id] = inv
        for issue_id in ids:
            issue, dest = by_id[issue_id]
            inv = invoices.get(issue_id)
            rows.append({
                "issue_id": issue.id, "issue_no": issue.issue_no,
                "issue_date": issue.issue_date, "posted_at": issue.posted_at,
                "indent_no": issue.indent_no, "project_id": issue.project_id,
                "project_name": issue.project_name, "warehouse_name": issue.warehouse_name,
                "destination_name": dest, "issue_status": issue.status,
                "total_items": issue.total_items, "total_qty": issue.total_qty,
                "total_value": issue.total_value,
                "invoice": None if inv is None else {
                    "id": inv.id, "invoice_no": inv.invoice_no, "status": inv.status,
                    "net_payable": inv.net_payable, "invoice_date": inv.invoice_date,
                    "current_approver_name": inv.current_approver_name,
                    "tax_mode": inv.tax_mode, "decision_note": inv.decision_note,
                },
            })
    return {"items": rows, "total": total, "page": params.page, "size": params.size,
            "counts": counts}


async def filter_options(db: AsyncSession, user) -> dict:
    """Every project and destination on an invoiceable issue this login can see —
    served, so the dropdowns offer exactly what the filters match."""
    destination_sql = _destination_name_sql()
    scope = await _issue_scope(db, user)
    projects = (await db.execute(
        select(m.MaterialIssue.project_id, func.max(m.MaterialIssue.project_name))
        .where(_posted_issues(), scope, m.MaterialIssue.project_id.isnot(None))
        .group_by(m.MaterialIssue.project_id).limit(2000))).all()
    sub = (select(destination_sql.label("name"))
           .where(_posted_issues(), scope).subquery())
    destinations = (await db.execute(
        select(sub.c.name, func.count()).where(sub.c.name.isnot(None))
        .group_by(sub.c.name).order_by(sub.c.name).limit(2000))).all()
    return {
        "projects": sorted(({"id": pid, "name": name or f"Project {pid}"}
                            for pid, name in projects), key=lambda p: p["name"].lower()),
        "destinations": [{"name": name, "count": count} for name, count in destinations],
    }


async def for_acknowledgement(db: AsyncSession, user, *, indent_id: int | None = None,
                              issue_id: int | None = None,
                              dispatch_id: int | None = None) -> dict:
    """The invoices behind what a site is acknowledging. APPROVED ones in full; ones
    still in approval are only counted, never priced — an unsigned price is not a
    price the receiver should be reading."""
    issue_ids: set[int] = set()
    if issue_id:
        issue_ids.add(issue_id)
    if indent_id:
        issue_ids |= set((await db.execute(
            select(m.MaterialIssue.id).where(m.MaterialIssue.indent_id == indent_id)
        )).scalars())
    if dispatch_id:
        issue_ids |= set((await db.execute(
            select(m.MaterialIssueLine.issue_id)
            .join(m.DispatchItem, m.DispatchItem.issue_item_id == m.MaterialIssueLine.id)
            .where(m.DispatchItem.dispatch_id == dispatch_id).distinct()
        )).scalars())
        ref = (await db.execute(select(m.Dispatch.ref_type, m.Dispatch.ref_id)
                                .where(m.Dispatch.id == dispatch_id))).first()
        if ref and ref[0] == "ISSUE" and ref[1]:
            issue_ids.add(ref[1])
    if not issue_ids:
        return {"invoices": [], "pending": []}
    rows = (await db.execute(
        select(m.IssueInvoice).options(selectinload(m.IssueInvoice.items))
        .where(m.IssueInvoice.issue_id.in_(issue_ids),
               m.IssueInvoice.status.in_((S.APPROVED.value, S.PENDING_APPROVAL.value)))
        .order_by(m.IssueInvoice.id))).scalars().all()
    return {
        "invoices": [invoice_view(r) for r in rows if r.status == S.APPROVED.value],
        "pending": [{"id": r.id, "invoice_no": r.invoice_no, "issue_no": r.issue_no}
                    for r in rows if r.status == S.PENDING_APPROVAL.value],
    }


async def invoice_for_download(db: AsyncSession, invoice_id: int) -> dict:
    return invoice_view(await _load_invoice(db, invoice_id))


def download_name(view: dict, ext: str) -> str:
    stem = view.get("invoice_no") or f"invoice-draft-{view['id']}"
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in stem) + f".{ext}"


__all__ = [
    "draft_for_issue", "create_invoice", "update_invoice", "submit_invoice",
    "act_on_invoice", "cancel_invoice", "get_invoice", "list_issues_for_invoicing",
    "filter_options", "for_acknowledgement", "invoice_view", "invoice_for_download",
    "approver_in_reach", "pan_from_gstin", "suggest_tax_mode",
]


async def pdf_download(db: AsyncSession, invoice_id: int, copy: str) -> tuple[bytes, str]:
    from app.modules.warehouse.invoice_documents import build_pdf

    view = await invoice_for_download(db, invoice_id)
    return build_pdf(view, (copy or "ORIGINAL").upper()), download_name(view, "pdf")


async def xlsx_download(db: AsyncSession, invoice_id: int) -> tuple[bytes, str]:
    from app.modules.warehouse.invoice_documents import build_xlsx

    view = await invoice_for_download(db, invoice_id)
    return build_xlsx(view), download_name(view, "xlsx")
