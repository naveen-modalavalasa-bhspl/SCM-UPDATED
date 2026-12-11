"""Create the items the hub dispatch sheets name that the item master lacks.

    cd backend
    .venv/Scripts/python -m scripts.create_hub_feed_items            # preview
    .venv/Scripts/python -m scripts.create_hub_feed_items --apply    # create

Each new item copies its master data (category, class, sub-class, owner department,
UOM, HSN, asset / batch / expiry / QC / serial flags) from the closest existing item,
gets its own general name (as every item here has), and brand + manufacturer
"Generic". Created through the same API the Masters screen uses, as --as (default
admin), so the item code is assigned by the normal rules. An item whose name already
exists is skipped, so a re-run creates nothing twice.

Then map the sheet spellings to the new codes in the feed's --items-map CSV
(e.g. "Gel tube (Yellow Vacume) 3.5 ml" -> the Gel Tube code this prints).
Check the HSN of each new item afterwards: it is the sibling's, not a looked-up one.
"""
import argparse
import asyncio
import logging
import sys

from sqlalchemy import text

#: (general-name code, item name, sibling item code it copies, sheet spelling)
NEW_ITEMS = [
    ("GTY", "Gel Tube Vacutainer (Yellow) 3.5 ml", "000102-002", "Gel tube (Yellow Vacume) 3.5 ml"),
    ("VND", "Vacutainer Needle 22 G", "000101-001", "Needle 22 g Vacume"),
    ("APR", "Apron", "150002-009", "Apron"),
    ("WBB", "Water Bubble 100 Litre (Blue)", "090000-001", "100 LTS WATER BUBBLES (BLUE)"),
    ("WBT", "Water Bubble 20 Litre", "090000-001", "WHATER BOBBULES 20 lts"),
    ("WDH", "Water Drum 100 Litre", "090001-001", "WHATER DRUMS 100 lts"),
]
COPIED = ("category_id", "item_class_id", "item_sub_class_id", "owner_department_id", "uom_id",
          "hsn_id", "is_asset", "is_batch_tracked", "is_serial_tracked", "is_imei_tracked",
          "has_expiry", "requires_qi")


async def main(args) -> int:
    logging.disable(logging.WARNING)
    from app.core.database import SessionLocal

    async with SessionLocal() as s:
        async def one(sql, **p):
            row = (await s.execute(text(sql), p)).mappings().first()
            return dict(row) if row else None

        actor = await one("SELECT id FROM hcm_employees WHERE emp_code=:c", c=args.as_user)
        if not actor:
            sys.exit(f"--as {args.as_user}: no such employee code")
        generic = await one("SELECT id FROM mst_brands WHERE name='Generic'")
        maker = await one("SELECT id FROM mst_manufacturers WHERE name='Generic'")
        if not generic or not maker:
            sys.exit("No brand / manufacturer named 'Generic' in the master")
        plan = []
        for gcode, name, sibling, sheet in NEW_ITEMS:
            have = await one("SELECT code FROM mst_items WHERE name=:n", n=name)
            sib = await one(f"SELECT code, {', '.join(COPIED)} FROM mst_items WHERE code=:c", c=sibling)
            if have:
                print(f"exists   {have['code']:<12} {name}")
            elif not sib:
                print(f"SKIPPED  {name}: sibling {sibling} not in the item master")
            else:
                print(f"create   {'':<12} {name}  (copies {sibling}; sheet name '{sheet}')")
                plan.append((gcode, name, sib, sheet))

    if not args.apply or not plan:
        print("\nPREVIEW ONLY - nothing written. Add --apply to create." if plan else "\nNothing to create.")
        return 0

    import httpx
    from app.core.security import create_access_token
    from app.main import app
    token = create_access_token(actor["id"], {"position_id": None})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local",
                                 headers={"Authorization": f"Bearer {token}"}) as c:
        async def call(method, url, **kw):
            r = await c.request(method, url, **kw)
            if r.status_code >= 400:
                sys.exit(f"{method} {url} -> {r.status_code}: {r.text[:500]}")
            return r.json()

        print("\nsheet_name,item_code")
        for gcode, name, sib, sheet in plan:
            g = await call("POST", "/api/general-names", json={
                "code": gcode, "name": name, "description": name, "brand_ids": [generic["id"]]})
            body = {k: (bool(sib[k]) if k.startswith(("is_", "has_", "requires_")) else sib[k])
                    for k in COPIED}
            body.update(name=name, general_name_id=g["id"], brand_id=generic["id"],
                        manufacturer_id=maker["id"], generate_unit_code=True,
                        description=f"Created for the hub dispatch back-load; copied from {sib['code']}")
            item = await call("POST", "/api/items", json=body)
            print(f'"{sheet}",{item["code"]}')
    return 0


async def _run(args) -> int:
    try:
        return await main(args)
    finally:
        from app.core.database import engine
        await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--apply", action="store_true", help="create; without it this is a preview")
    p.add_argument("--as", dest="as_user", default="admin", help="employee code that acts")
    sys.exit(asyncio.run(_run(p.parse_args())))
