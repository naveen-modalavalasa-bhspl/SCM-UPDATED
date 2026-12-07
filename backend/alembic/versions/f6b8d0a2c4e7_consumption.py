"""consumption: the con_ tables (2026-12-07)

* `con_consumptions` — one entry an end user recorded against the stock at their own point.
* `con_consumption_items` — its lines, with the slices each one drew so a reversal can put
  them back exactly.

Idempotent: a table is created only when missing, because `scripts.bootstrap` also builds
any table the models have and the database lacks.

Revision ID: f6b8d0a2c4e7
Revises: e5a7c9b1d3f6
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6b8d0a2c4e7"
down_revision: Union[str, Sequence[str], None] = "e5a7c9b1d3f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "con_consumptions" not in tables:
        op.create_table(
            "con_consumptions",
            sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
            sa.Column("consumption_no", sa.String(50), nullable=False, unique=True),
            sa.Column("entry_type", sa.String(20), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("warehouse_id", sa.BigInteger, nullable=False),
            sa.Column("warehouse_name", sa.String(200), nullable=True),
            sa.Column("consumed_on", sa.Date, nullable=False),
            sa.Column("reason", sa.String(30), nullable=True),
            sa.Column("remarks", sa.Text, nullable=True),
            sa.Column("total_qty", sa.Numeric(16, 3), nullable=False,
                      server_default="0"),
            sa.Column("created_by_id", sa.BigInteger, nullable=True),
            sa.Column("created_by_name", sa.String(200), nullable=True),
            sa.Column("position_id", sa.BigInteger, nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column("reversed_by_id", sa.BigInteger, nullable=True),
            sa.Column("reversed_by_name", sa.String(200), nullable=True),
            sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("reversal_reason", sa.Text, nullable=True),
        )
        for col in ("entry_type", "status", "warehouse_id", "consumed_on",
                    "created_by_id", "position_id", "reversed_by_id"):
            op.create_index(f"ix_con_consumptions_{col}", "con_consumptions", [col])
        op.create_index("ix_con_consumptions_wh_date", "con_consumptions",
                        ["warehouse_id", "consumed_on"])
    if "con_consumption_items" not in tables:
        op.create_table(
            "con_consumption_items",
            sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
            sa.Column("consumption_id", sa.BigInteger,
                      sa.ForeignKey("con_consumptions.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("item_id", sa.BigInteger, sa.ForeignKey("mst_items.id"),
                      nullable=False),
            sa.Column("item_code", sa.String(50), nullable=True),
            sa.Column("item_name", sa.String(300), nullable=True),
            sa.Column("uom_code", sa.String(20), nullable=True),
            sa.Column("quantity", sa.Numeric(16, 3), nullable=False),
            sa.Column("batch_no", sa.String(50), nullable=True),
            sa.Column("expiry_date", sa.Date, nullable=True),
            sa.Column("brand_id", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("variant_id", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("model_id", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("slices", sa.JSON, nullable=True),
        )
        op.create_index("ix_con_consumption_items_consumption_id",
                        "con_consumption_items", ["consumption_id"])
        op.create_index("ix_con_consumption_items_item_id", "con_consumption_items",
                        ["item_id"])


def downgrade() -> None:
    # Entries are a record of stock that left a shelf; dropping them would erase the only
    # explanation for ledger rows that stay. Nothing is dropped.
    pass
