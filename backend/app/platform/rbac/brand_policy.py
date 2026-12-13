"""Who may pick or change a brand on which document (2026-12-13).

Every document in the chain — indent, allocation, requisition,
RFQ / quote change, PO, GRN, material issue, return — names a brand / variant / model
per line, usually CARRIED from the document before it. Whether a person may name a
different one is now a permission per document (`permissions.BRAND_*`), decided per
role on the Roles screen.

`assert_brand_allowed` is the ONE check every module calls, at the one place it
already decides a line's brand. Same brand as carried → always fine. Another brand,
or a brand where the document before said "Any" → only with that document's code.
Refused in a sentence that names the line, both brands and the permission to ask for.

Hiding the picker is not security (rule 6): the screen locks it, this refuses it.
Suppliers have no roles; their switch is the setting `SUPPLIER_SETTING`, read through
`supplier_may_change_brand`.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PermissionError_
from app.platform.rbac import permissions as perms
from app.platform.rbac.service import get_user_permissions

#: `sys_settings` key — may a supplier quote or despatch another brand than asked?
#: Unset reads as yes: what suppliers could always do.
SUPPLIER_SETTING = "procurement.supplier_may_change_brand"

#: What each code lets a person do, in the words of the refusal.
_WHAT = {
    perms.BRAND_PICK_INDENT: "pick the brand on an indent",
    perms.BRAND_CHANGE_ALLOCATION: "give another brand when allocating",
    perms.BRAND_CHANGE_REQUISITION: "change the brand on a requisition",
    perms.BRAND_CHANGE_RFQ: "change the brand on an RFQ",
    perms.BRAND_CHANGE_PO: "change the brand on a purchase order",
    perms.BRAND_CHANGE_GRN: "receive another brand than the order named",
    perms.BRAND_CHANGE_ISSUE: "issue another brand than was allocated",
    perms.BRAND_CHANGE_RETURN: "return another brand",
}


def combo_of(source) -> tuple[int, int, int] | None:
    """A line's (brand, variant, model), or None where it names none ("Any")."""
    if source is None:
        return None
    get = (source.get if isinstance(source, dict)
           else (lambda k, d=None: getattr(source, k, d)))
    brand = int(get("brand_id") or 0)
    if not brand:
        return None
    return (brand, int(get("variant_id") or 0), int(get("model_id") or 0))


def _words(source) -> str:
    if combo_of(source) is None:
        return "any brand"
    get = (source.get if isinstance(source, dict)
           else (lambda k, d=None: getattr(source, k, d)))
    return " · ".join(p for p in (get("brand_name"), get("variant_name"),
                                  get("model_name")) if p) or f"brand {get('brand_id')}"


async def _named(db: AsyncSession, source):
    """The line as words can name it. A client usually sends the ids alone, and
    "brand 2" in a refusal tells a storekeeper nothing — so the names are read from
    the masters, only on the path that refuses (three tiny lookups, never per line)."""
    combo = combo_of(source)
    get = (source.get if isinstance(source, dict)
           else (lambda k, d=None: getattr(source, k, d)))
    if combo is None or get("brand_name"):
        return source
    from sqlalchemy import select
    from app.shared.models.master import Brand, BrandModel, BrandVariant
    names = {}
    for key, model, ident in (("brand_name", Brand, combo[0]),
                              ("variant_name", BrandVariant, combo[1]),
                              ("model_name", BrandModel, combo[2])):
        if ident:
            names[key] = (await db.execute(
                select(model.name).where(model.id == ident))).scalar_one_or_none()
    return {"brand_id": combo[0], "variant_id": combo[1], "model_id": combo[2], **names}


def is_brand_change(carried, chosen) -> bool:
    """Does `chosen` name a brand the document before did not? (None = names none.)"""
    new = combo_of(chosen)
    return new is not None and new != combo_of(carried)


async def may_change_brand(db: AsyncSession, user, code: str) -> bool:
    """For a screen or a caller that wants to ask, not refuse. No user = a system
    path (raised by code, nobody at a form): never held back."""
    if user is None:
        return True
    return code in await get_user_permissions(db, user)


async def assert_brand_allowed(db: AsyncSession, user, *, code: str, carried, chosen,
                               label: str = "A line") -> None:
    """Refuse a brand this person may not name on this document.

    `carried` is the line's brand as the document before had it (None / "Any" when it
    named none); `chosen` is what this save names. Same → fine; nothing named → fine
    (the line keeps what it carried); otherwise only with `code`.
    """
    if not is_brand_change(carried, chosen):
        return
    if await may_change_brand(db, user, code):
        return
    was = _words(await _named(db, carried))
    raise PermissionError_(
        f"{label}: you may not {_WHAT.get(code, 'change the brand here')} "
        f"({was} → {_words(await _named(db, chosen))}). It stays {was}; ask someone "
        "whose role allows "
        "it, or an admin on Settings › Roles.",
        title="Brand change not allowed",
    )


async def supplier_may_change_brand(db: AsyncSession) -> bool:
    from app.platform.settings.service import get_setting
    value = (await get_setting(db, SUPPLIER_SETTING, "true") or "true").strip().lower()
    return value not in ("false", "0", "no", "off")


async def assert_supplier_brand(db: AsyncSession, *, carried, chosen,
                                label: str = "A line") -> None:
    """A supplier offering or sending another brand than was asked — allowed unless
    the setting `SUPPLIER_SETTING` says no. Suppliers have no roles, so it is one
    switch for every supplier."""
    if not is_brand_change(carried, chosen):
        return
    if await supplier_may_change_brand(db):
        return
    asked = _words(await _named(db, carried))
    raise PermissionError_(
        f"{label}: the buyer asked for {asked}, and this company does not accept "
        f"another brand from suppliers ({_words(await _named(db, chosen))}). Quote or "
        f"send {asked}, or ask the buyer to change the order.",
        title="Brand change not accepted",
    )
