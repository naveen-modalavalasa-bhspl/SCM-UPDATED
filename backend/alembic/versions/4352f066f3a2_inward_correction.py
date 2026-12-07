"""inward correction: the audit's link to its source document, and the receipt's corrected quantity

Revision ID: 4352f066f3a2
Revises: e1f2a3b4c5d7
Create Date: 2026-12-02

An INWARD_CORRECTION is a stock audit that takes stock back off an inward (goods
receipt) that booked in more than was physically there.

  inv_adjustments.source_type / source_id / source_no   the document it corrects
  inv_adjustment_items.source_line_id                   the receipt line each write-off corrects
  inb_receipt_items.corrected_qty                       how much a line has had corrected away

All columns are nullable or default to 0, so existing rows are untouched and the
migration is idempotent: a database that already has a column is left alone.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "4352f066f3a2"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return False
    return column in [c["name"] for c in inspector.get_columns(table)]


def _has_index(table: str, name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return False
    return name in [i["name"] for i in inspector.get_indexes(table)]


def upgrade() -> None:
    if not _has_column("inv_adjustments", "source_type"):
        op.add_column("inv_adjustments", sa.Column("source_type", sa.String(30), nullable=True))
    if not _has_column("inv_adjustments", "source_id"):
        op.add_column("inv_adjustments", sa.Column("source_id", sa.BigInteger, nullable=True))
    if not _has_column("inv_adjustments", "source_no"):
        op.add_column("inv_adjustments", sa.Column("source_no", sa.String(50), nullable=True))
    if not _has_index("inv_adjustments", "ix_inv_adjustments_source_id"):
        op.create_index("ix_inv_adjustments_source_id", "inv_adjustments", ["source_id"])

    if not _has_column("inv_adjustment_items", "source_line_id"):
        op.add_column("inv_adjustment_items",
                      sa.Column("source_line_id", sa.BigInteger, nullable=True))
    if not _has_index("inv_adjustment_items", "ix_inv_adjustment_items_source_line_id"):
        op.create_index("ix_inv_adjustment_items_source_line_id", "inv_adjustment_items",
                        ["source_line_id"])

    if not _has_column("inb_receipt_items", "corrected_qty"):
        op.add_column(
            "inb_receipt_items",
            sa.Column("corrected_qty", sa.Numeric(16, 3), nullable=False,
                      server_default="0"),
        )


def downgrade() -> None:
    if _has_column("inb_receipt_items", "corrected_qty"):
        op.drop_column("inb_receipt_items", "corrected_qty")
    if _has_index("inv_adjustment_items", "ix_inv_adjustment_items_source_line_id"):
        op.drop_index("ix_inv_adjustment_items_source_line_id", table_name="inv_adjustment_items")
    if _has_column("inv_adjustment_items", "source_line_id"):
        op.drop_column("inv_adjustment_items", "source_line_id")
    if _has_index("inv_adjustments", "ix_inv_adjustments_source_id"):
        op.drop_index("ix_inv_adjustments_source_id", table_name="inv_adjustments")
    for column in ("source_no", "source_id", "source_type"):
        if _has_column("inv_adjustments", column):
            op.drop_column("inv_adjustments", column)
