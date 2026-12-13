"""one press, one answer: sys_idempotency_keys (2026-12-13)

The stored answer to each press of a stock-step button, so a request the browser sends
again runs nothing twice (`platform/settings/press_once.py`). Idempotent.

Also the MERGE POINT for the two heads this tree had grown — `a3c5e7b9d1f2` (indent
line partial exclusion) and `b4d6f8a0c2e3` (a PO's warehouse). `alembic upgrade head`
refuses to move with two heads, which is how an unapplied migration turns into a 500.

Revision ID: c5e7a9b1d3f6
Revises: a3c5e7b9d1f2, b4d6f8a0c2e3
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision: str = "c5e7a9b1d3f6"
down_revision: Union[str, Sequence[str], None] = ("a3c5e7b9d1f2", "b4d6f8a0c2e3")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "sys_idempotency_keys"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("press_key", sa.String(80), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("status_code", sa.Integer, nullable=True),
        sa.Column("content_type", sa.String(100), nullable=True),
        sa.Column("body", sa.Text().with_variant(mysql.LONGTEXT(), "mysql"), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("press_key", name="uq_sys_idempotency_keys_press_key"),
    )
    op.create_index("ix_sys_idempotency_keys_created_at", TABLE, ["created_at"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(TABLE):
        op.drop_table(TABLE)
