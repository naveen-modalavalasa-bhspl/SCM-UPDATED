"""issue invoices (2026-12-10) — and the merge of the two heads before it

`out_issue_invoices` / `out_issue_invoice_items`: a GST invoice for a posted material
issue, priced off each line's batch and signed on the ISSUE_INVOICE ladder. Nothing
else changes; the issue flow does not wait for it.

Also the merge point for `a3c5e7b9d1f2` (indent partial exclusion) and
`b4d6f8a0c2e3` (PO warehouse), which had left the tree with two heads — and
`alembic upgrade head` refuses to move with two. Idempotent.

Revision ID: c5e7a9b1d3f6
Revises: a3c5e7b9d1f2, b4d6f8a0c2e3
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c5e7a9b1d3f6"
down_revision: Union[str, Sequence[str], None] = ("a3c5e7b9d1f2", "b4d6f8a0c2e3")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MONEY = sa.Numeric(16, 2)
RATE = sa.Numeric(16, 4)
QTY = sa.Numeric(16, 3)
PCT = sa.Numeric(6, 3)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("out_issue_invoices"):
        op.create_table(
            "out_issue_invoices",
            sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
            sa.Column("invoice_no", sa.String(50), nullable=True, unique=True),
            sa.Column("invoice_date", sa.Date, nullable=False),
            sa.Column("issue_id", sa.BigInteger, nullable=False, index=True),
            sa.Column("issue_no", sa.String(50)),
            sa.Column("indent_id", sa.BigInteger, index=True),
            sa.Column("indent_no", sa.String(50)),
            sa.Column("warehouse_id", sa.BigInteger, index=True),
            sa.Column("warehouse_name", sa.String(200)),
            sa.Column("project_id", sa.BigInteger, index=True),
            sa.Column("project_name", sa.String(200)),
            sa.Column("destination_key", sa.String(80), index=True),
            sa.Column("destination_name", sa.String(200)),
            sa.Column("tax_mode", sa.String(12), nullable=False),
            sa.Column("rate_includes_tax", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("invoice_type", sa.String(20), nullable=False, server_default="Credit"),
            sa.Column("round_off", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("seller", sa.JSON),
            sa.Column("buyer", sa.JSON),
            sa.Column("transport", sa.String(200)),
            sa.Column("vehicle_no", sa.String(50)),
            sa.Column("ack_no", sa.String(100)),
            sa.Column("irn_no", sa.String(200)),
            sa.Column("note", sa.String(500)),
            sa.Column("discount_pct", PCT, nullable=False, server_default="0"),
            sa.Column("adjust_amt", MONEY, nullable=False, server_default="0"),
            sa.Column("rounding_amt", MONEY, nullable=False, server_default="0"),
            sa.Column("sub_total", MONEY, nullable=False, server_default="0"),
            sa.Column("discount_amt", MONEY, nullable=False, server_default="0"),
            sa.Column("taxable_total", MONEY, nullable=False, server_default="0"),
            sa.Column("gst_total", MONEY, nullable=False, server_default="0"),
            sa.Column("net_payable", MONEY, nullable=False, server_default="0"),
            sa.Column("item_count", sa.Integer, nullable=False, server_default="0"),
            sa.Column("unit_count", QTY, nullable=False, server_default="0"),
            sa.Column("slabs", sa.JSON),
            sa.Column("status", sa.String(30), nullable=False, index=True),
            sa.Column("current_approver_name", sa.String(300)),
            sa.Column("submitted_at", sa.DateTime),
            sa.Column("approved_by_id", sa.BigInteger, index=True),
            sa.Column("approved_by_name", sa.String(200)),
            sa.Column("approved_at", sa.DateTime),
            sa.Column("decision_note", sa.String(500)),
            sa.Column("created_by_id", sa.BigInteger, index=True),
            sa.Column("created_by_name", sa.String(200)),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False),
        )
    if not inspector.has_table("out_issue_invoice_items"):
        op.create_table(
            "out_issue_invoice_items",
            sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
            sa.Column("invoice_id", sa.BigInteger,
                      sa.ForeignKey("out_issue_invoices.id", ondelete="CASCADE"),
                      nullable=False, index=True),
            sa.Column("line_no", sa.Integer, nullable=False, server_default="1"),
            sa.Column("issue_item_ids", sa.JSON),
            sa.Column("item_id", sa.BigInteger, nullable=False),
            sa.Column("item_code", sa.String(50)),
            sa.Column("item_name", sa.String(300)),
            sa.Column("pack", sa.String(100)),
            sa.Column("mrp", RATE),
            sa.Column("hsn_code", sa.String(20)),
            sa.Column("batch_id", sa.BigInteger),
            sa.Column("batch_no", sa.String(50)),
            sa.Column("expiry_date", sa.Date),
            sa.Column("qty", QTY, nullable=False, server_default="0"),
            sa.Column("rate", RATE, nullable=False, server_default="0"),
            sa.Column("rate_source", sa.String(20)),
            sa.Column("gst_pct", PCT, nullable=False, server_default="0"),
            sa.Column("taxable_amt", MONEY, nullable=False, server_default="0"),
            sa.Column("cgst_pct", PCT, nullable=False, server_default="0"),
            sa.Column("cgst_amt", MONEY, nullable=False, server_default="0"),
            sa.Column("sgst_pct", PCT, nullable=False, server_default="0"),
            sa.Column("sgst_amt", MONEY, nullable=False, server_default="0"),
            sa.Column("igst_pct", PCT, nullable=False, server_default="0"),
            sa.Column("igst_amt", MONEY, nullable=False, server_default="0"),
            sa.Column("total_amt", MONEY, nullable=False, server_default="0"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("out_issue_invoice_items"):
        op.drop_table("out_issue_invoice_items")
    if inspector.has_table("out_issue_invoices"):
        op.drop_table("out_issue_invoices")
