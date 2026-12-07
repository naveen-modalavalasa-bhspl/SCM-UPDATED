"""Consumption's own vocabulary.

Kept here rather than in `app.shared.enums`, which is the lead's file: nothing outside this
module reads these strings except through the API, so the module can name its own states
(`returns/enums.py` and `warehouse/enums.py` set the precedent).

The two entry types are the SAME two heads the clinic feed already posts under
(`shared.enums.RefType.CONSUMPTION` / `.WASTAGE`): a unit used and a unit spoiled cost
against different things, so they are two kinds of entry, never one row with two numbers.
"""
from enum import Enum

# `sys_doc_series.doc_type`. A series is created on first use if nobody configured one.
NUMBER_SERIES = "consumption"


class EntryType(str, Enum):
    CONSUMPTION = "CONSUMPTION"
    WASTAGE = "WASTAGE"


class ConsumptionStatus(str, Enum):
    # An entry takes stock off the shelf the moment it is saved, so there is no draft.
    POSTED = "POSTED"
    # Taken back: the stock went back where it came from. The row is kept, never deleted.
    REVERSED = "REVERSED"


class WastageReason(str, Enum):
    DAMAGED = "DAMAGED"
    EXPIRED = "EXPIRED"
    SPOILED = "SPOILED"
    LOST = "LOST"
    OTHER = "OTHER"


#: Served to the screen (`GET /api/consumption/meta`), never re-typed in it.
ENTRY_TYPE_META = [
    {"value": EntryType.CONSUMPTION.value, "label": "Consumption",
     "hint": "Used up in the course of work"},
    {"value": EntryType.WASTAGE.value, "label": "Wastage",
     "hint": "Spoiled, damaged, expired or lost — needs a reason"},
]

WASTAGE_REASON_META = [
    {"value": WastageReason.DAMAGED.value, "label": "Damaged"},
    {"value": WastageReason.EXPIRED.value, "label": "Expired"},
    {"value": WastageReason.SPOILED.value, "label": "Spoiled"},
    {"value": WastageReason.LOST.value, "label": "Lost"},
    {"value": WastageReason.OTHER.value, "label": "Other (say why in remarks)"},
]
