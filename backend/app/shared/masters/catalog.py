"""The item catalog: the ONE slim copy of the item master every dropdown shares (2026-12-10).

Item dropdowns used to read the master four different ways — procurement paged the
whole of `/api/items` with every column on every row, indents read
`/api/indents/eligible-items` capped at 500, the warehouse its own `/options/items`,
inventory its own catalogue — each with its own cache, its own ceiling and its own
idea of what an item row looks like. Item 501 could be raised on a PO and not on an
indent.

This serves every ACTIVE item once, unpaged, with only what a picker draws and what a
line copies when an item is picked: about 100 bytes a row, so 20,000 items is ~2 MB
before gzip. The browser loads it once per login (`shared/catalog/itemCatalog.ts`),
keeps it 30 minutes, refreshes it in the background, and drops it the moment an item
is saved or the user logs out.

It is the MASTER, not an access rule. A restriction (item eligibility) is served
separately as a short list of ids (`indents.eligibility.denied_item_ids`) and applied
on top on screen; the save checks again on the server, as it always did.

The ETag is a hash of the body. The browser's own HTTP cache revalidates with it
(`Cache-Control: private, no-cache`), so an unchanged catalog costs a 304 and no
transfer, without the screen having to know.
"""
from __future__ import annotations

import hashlib
import json

from fastapi import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.models.master import Item

CATALOG_FIELDS = (
    "id", "code", "name", "uom_code", "category_id", "category_name",
    "brand_name", "tax_percent", "description",
)


async def item_catalog(db: AsyncSession) -> list[dict]:
    """Every active item, slim. Ordered by id: indexed, unique, stable (CLAUDE.md,
    "Never sort a list on a non-indexed column")."""
    rows = (await db.execute(
        select(Item.id, Item.code, Item.name, Item.uom_code, Item.category_id,
               Item.category_name, Item.brand_name, Item.tax_percent, Item.description)
        .where(Item.is_active.is_(True))
        .order_by(Item.id)
    )).all()
    return [{
        "id": r.id, "code": r.code, "name": r.name, "uom_code": r.uom_code,
        "category_id": r.category_id, "category_name": r.category_name,
        "brand_name": r.brand_name,
        # NULL stays NULL: 0% is a real rate (see defs.item_out).
        "tax_percent": float(r.tax_percent) if r.tax_percent is not None else None,
        "description": r.description,
    } for r in rows]


def catalog_body(items: list[dict]) -> tuple[bytes, str]:
    """The response bytes and their ETag."""
    body = json.dumps({"items": items, "total": len(items)},
                      separators=(",", ":"), ensure_ascii=False, default=str).encode()
    return body, '"' + hashlib.sha1(body).hexdigest() + '"'


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    candidates = {tag.strip().removeprefix("W/") for tag in if_none_match.split(",")}
    return etag in candidates or "*" in candidates


async def catalog_response(db: AsyncSession, if_none_match: str | None) -> Response:
    """200 with the catalog, or 304 when the caller already holds this exact one."""
    body, etag = catalog_body(await item_catalog(db))
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
