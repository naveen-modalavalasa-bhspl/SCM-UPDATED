"""con_ tables — what an end user used (or wasted) from the stock at their own point.

An entry is the ONLY fact this module records. The stock itself is not duplicated here:
saving an entry takes the quantity off the shelf through `inventory.service.move_stock_out`
(rule 7), and `slices` on each line remembers exactly which rows it drew from, so a
reversal puts every unit back where it came from at the rate it left at.
"""
from sqlalchemy import (
    BigInteger, Column, Date, DateTime, ForeignKey, Index, JSON, Numeric, String, Text,
)
from sqlalchemy.orm import relationship

from app.core.database import Base
from app.modules.consumption.enums import ConsumptionStatus, EntryType
from app.shared.models.base import created_at_col, pk, soft_fk, updated_at_col


class Consumption(Base):
    """`con_consumptions` — one entry: several items used (or wasted) at one point."""
    __tablename__ = "con_consumptions"
    __table_args__ = (Index("ix_con_consumptions_wh_date", "warehouse_id", "consumed_on"),)

    id = pk()
    consumption_no = Column(String(50), unique=True, nullable=False)
    entry_type = Column(String(20), nullable=False, index=True,
                        default=EntryType.CONSUMPTION.value)
    status = Column(String(20), nullable=False, index=True,
                    default=ConsumptionStatus.POSTED.value)

    # The stocking point the stock was taken from. Soft FK + snapshot, like every
    # document: the name printed here never changes when the point is renamed.
    warehouse_id = Column(BigInteger, nullable=False, index=True)
    warehouse_name = Column(String(200), nullable=True)

    consumed_on = Column(Date, nullable=False, index=True)
    # WastageReason — required for WASTAGE, empty for CONSUMPTION.
    reason = Column(String(30), nullable=True)
    remarks = Column(Text, nullable=True)
    total_qty = Column(Numeric(16, 3), nullable=False, default=0)

    created_by_id = soft_fk()
    created_by_name = Column(String(200), nullable=True)
    position_id = soft_fk()
    created_at = created_at_col()
    updated_at = updated_at_col()

    reversed_by_id = soft_fk()
    reversed_by_name = Column(String(200), nullable=True)
    reversed_at = Column(DateTime(timezone=True), nullable=True)
    reversal_reason = Column(Text, nullable=True)

    items = relationship("ConsumptionItem", back_populates="consumption",
                         cascade="all, delete-orphan", order_by="ConsumptionItem.id")


class ConsumptionItem(Base):
    """`con_consumption_items` — one line: an item, how much, and what it was drawn from."""
    __tablename__ = "con_consumption_items"

    id = pk()
    consumption_id = Column(ForeignKey("con_consumptions.id", ondelete="CASCADE"),
                            index=True, nullable=False)
    item_id = Column(ForeignKey("mst_items.id"), index=True, nullable=False)
    item_code = Column(String(50), nullable=True)      # snapshot
    item_name = Column(String(300), nullable=True)     # snapshot
    uom_code = Column(String(20), nullable=True)       # snapshot
    quantity = Column(Numeric(16, 3), nullable=False)
    batch_no = Column(String(50), nullable=True)       # snapshot, for reading the entry
    expiry_date = Column(Date, nullable=True)
    brand_id = Column(BigInteger, nullable=False, default=0, server_default="0")
    variant_id = Column(BigInteger, nullable=False, default=0, server_default="0")
    model_id = Column(BigInteger, nullable=False, default=0, server_default="0")
    # What `move_stock_out` drew: bin, batch, project, combination, qty and rate per
    # slice, with Decimals as strings. A reversal reads this and nothing else, so it can
    # only ever put back what this line took.
    slices = Column(JSON, nullable=True)

    consumption = relationship("Consumption", back_populates="items")
