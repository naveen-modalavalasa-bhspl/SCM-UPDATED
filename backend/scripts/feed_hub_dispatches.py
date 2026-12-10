"""Back-load the hub dispatch sheets: inward at the central warehouse, then out to
each hub and on to each MMU vehicle (LIP), acknowledged at every point, so the stock
balance of every hub and vehicle shows what was sent to it.

    cd backend
    .venv/Scripts/python -m scripts.feed_hub_dispatches --data-dir "D:/Hubs Dispatches"
    .venv/Scripts/python -m scripts.feed_hub_dispatches --data-dir "D:/Hubs Dispatches" \
        --hub BUDEMBO --apply --handover-phone 9XXXXXXXXX

A bare run is a PREVIEW: it reads the sheets and the database and prints, hub by hub,
what it would create and which lines it cannot load and why. Nothing is written
without --apply. Run the preview first, every time.

WHAT IT DOES, per hub. Every step is the same API call a screen makes, made as the
user named by --as (default `admin`), so numbering, approvals, QC, FEFO and the stock
ledger are exactly the normal ones:

  1. Warehouses. Nothing is seeded except the stocking points that are missing:
     - the hub becomes an MDP: MDP-<office id> when its HCM office is found by name
       (e.g. "PHC Budambo Colony-HUB"), else HUB-<KEY>;
     - each vehicle column becomes an LIP: LIP-<office id> when an HCM office is named
       for that vehicle number (AP-104-MMU-<place>-<plate>), else LIP-<PLATE>.
     The MDP-/LIP-<office id> codes are the ones the HCM sync itself gives, so the day
     HCM activates the store-keeper posts there, the sync adopts these warehouses and
     links the people. An existing warehouse with the code is used as it is.
  2. GRN (DIRECT, no PO) at --source for everything the hub's sheets list, QC passed,
     put away (--putaway-location; reagents to --cold-location).
  3. Material issue source -> hub for all of it: submit, approve, post, outward QC,
     consignment, Logistics dispatch (mode DIRECT), gate release, acknowledgement.
     Stock lands in the hub's balance when it is acknowledged.
  4. The same, hub -> each vehicle, for that vehicle's column. The hub keeps its own
     consumables and the reagents.

ITEMS are matched by NAME against the item master (case, spaces and punctuation
ignored). Nothing is created in the item master. A name that matches nothing, or more
than one item, is listed and left out; --items-map takes a CSV (sheet_name,item_code)
to name the item for those. --plates-map does the same for vehicles
(hub,sheet_plate,office_id) when a sheet's vehicle number is mistyped.

WHAT THE SERVER REQUIRES, which this script supplies or refuses:
  * Batch-tracked items need a batch: reagents carry theirs; others get HUBFEED-<date>.
  * Items with expiry need a date: reagents carry theirs; for the rest pass
    --default-expiry YYYY-MM-DD or they are left out (the sheets have none).
  * Serial/IMEI-tracked items need serials the sheets do not have: left out.
  * Issues take the EARLIEST-EXPIRING stock first (FEFO), so the batch received in
    step 2 is not necessarily the batch issued; the quantities always match the sheets.
  * Put-away codes every unit, so a document carries at most CHUNK units and a bigger
    leg becomes several documents.
  * Acknowledging needs a photo of the consignment and of each item. None exist, so
    the files attached are generated images named and labelled
    "BACKFILL - NO PHOTO TAKEN"; nobody can mistake them for evidence.

RESUMABLE. Every document carries a tag in its remarks ([HUBFEED:<hub>:<leg>...]).
A re-run finds each one and continues it from its status; a finished leg is skipped.
If a run stops, fix the cause and run the same command again.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import io
import logging
import re
import struct
import sys
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import openpyxl
from sqlalchemy import bindparam, text

CHUNK = 5000  # units per GRN line and per issue document (codes are minted per unit)
TAG = "HUBFEED"
PLATE_RE = re.compile(r"^S?AP\s*\d", re.I)
OFFICE_PLATE_RE = re.compile(r"([A-Z]{2}\d{1,2}[A-Z]{1,3}\d{3,4})$")
DONE_ISSUE = {"ACKNOWLEDGED", "CLOSED"}
DEAD = {"CANCELLED", "REJECTED"}

#: The hubs in the sheets. `file` picks the hub's workbook by file name, `reagents`
#: its sheet in the reagent-batch workbook, `office` its HCM office by name (SQL LIKE).
HUBS = {
    "ANANDAPURAM": {"file": "anandapuram", "reagents": "ANANDAPURAM", "office": "%Anandapuram%HUB%"},
    "ARAKU": {"file": "araku", "reagents": "ARAKU", "office": "%Araku%HUB%"},
    "A_KONDURU": {"file": "a konduru", "reagents": "A.KONDURU", "office": "%A.Konduru%HUB%"},
    "BUDEMBO": {"file": "budembo", "reagents": "BUDAMBO", "office": "%Budambo%HUB%"},
    "ITHAVARAM": {"file": "ithavaram", "reagents": "ITHAVARAM", "office": "%Ithavaram%HUB%"},
    "LAVERU": {"file": "laveru", "reagents": "LAVERU", "office": "%Laveru%HUB%"},
    "MADHAVAPATNAM": {"file": "madhavapatanam", "reagents": "MADAVAPATNAM",
                      "office": "%Madhavapatnam%HUB%"},
    "SARVAKOTA": {"file": "sarvakota", "reagents": "SAVARKOTA", "office": "%Saravakota%HUB%"},
}


def squash(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def name_key(value) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def plate_key(value) -> str:
    return re.sub(r"\s+", "", str(value)).upper()


def num(value) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    try:
        return Decimal(str(value).strip())
    except Exception:
        return None


# --------------------------------------------------------------------------- sheets
@dataclass
class Line:
    hub: str
    dest: str                    # "HUB" or the vehicle number as written in the sheet
    name: str                    # item name as written in the sheet
    qty: Decimal
    kind: str                    # HUB | VEHICLE | REAGENT
    where: str                   # file / sheet / row, for messages
    batch_no: str | None = None
    expiry: dt.date | None = None
    item: dict | None = None
    problems: list[str] = field(default_factory=list)


def _header(rows, names):
    for i, row in enumerate(rows[:8]):
        for j, cell in enumerate(row):
            if isinstance(cell, str) and squash(cell).upper() in names:
                return i, j
    return None, None


def _data_rows(rows, start, name_col):
    for r_no, row in enumerate(rows[start + 1:], start=start + 2):
        sno = row[name_col - 1] if name_col > 0 else None
        name = row[name_col] if name_col < len(row) else None
        if num(sno) is None or not isinstance(name, str) or not name.strip():
            continue
        yield r_no, row, squash(name)


def read_hub_workbook(path: Path, hub: str, notes: list[str]) -> list[Line]:
    out: list[Line] = []
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    for ws in wb.worksheets:
        where = f"{path.name} / {ws.title}"
        if "REAGENT" in ws.title.upper():
            notes.append(f"{where}: reagents are read from the reagent-batch workbook")
            continue
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        h, name_col = _header(rows, {"PARTICULARS", "ITEM NAME"})
        if h is None:
            continue
        header = [squash(c).upper() if c is not None else "" for c in rows[h]]
        plates = [(j, squash(c)) for j, c in enumerate(rows[h])
                  if isinstance(c, str) and PLATE_RE.match(c.strip())]
        if plates:
            seen: set[str] = set()
            for j, plate in plates:
                repeated = plate_key(plate) in seen
                seen.add(plate_key(plate))
                for r_no, row, name in _data_rows(rows, h, name_col):
                    q = num(row[j]) if j < len(row) else None
                    if q and q > 0:
                        line = Line(hub, plate, name, q, "VEHICLE", f"{where} row {r_no} col {plate}")
                        if repeated:
                            line.problems.append(f"vehicle {plate} has a second column in this sheet")
                        out.append(line)
            continue
        qcol = next((j for j, c in enumerate(header) if "DISPATCH" in c), None)
        if qcol is None:
            qcol = next((j for j, c in enumerate(header) if c == "QUANTITY"), None)
            notes.append(f"{where}: no DISPATCH column, QUANTITY used")
        for r_no, row, name in _data_rows(rows, h, name_col):
            q = num(row[qcol]) if qcol is not None and qcol < len(row) else None
            if q and q > 0:
                out.append(Line(hub, "HUB", name, q, "HUB", f"{where} row {r_no}"))
    return out


def read_reagent_workbook(path: Path, notes: list[str]) -> list[Line]:
    out: list[Line] = []
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    for ws in wb.worksheets:
        hub = next((k for k, h in HUBS.items() if h["reagents"] in ws.title.upper()), None)
        if hub is None:
            notes.append(f"{path.name} / {ws.title}: matches no hub, sheet ignored")
            continue
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        h, name_col = _header(rows, {"PRODUCT NAME"})
        if h is None:
            continue
        header = [squash(c).upper() if c is not None else "" for c in rows[h]]
        qcol = header.index("QTY") if "QTY" in header else next(
            (j for j, c in enumerate(header) if "QTY" in c), None)
        bcol = next((j for j, c in enumerate(header) if "BATCH" in c), None)
        ecol = next((j for j, c in enumerate(header) if c in ("EXP", "EXPIRY")), None)
        # Every sheet's QTY is "packs for ONE vehicle" x the vehicle count its title
        # carries ("BUDAMBO-14", "KAKINADA=12"). Where QTY is blank, work it out the same
        # way rather than drop the reagents.
        pcol = next((j for j, c in enumerate(header) if "ONE VEHICLE" in c), None)
        count = None
        for r in rows[:h]:
            for c in r:
                hit = re.search(r"[=-]\s*(\d+)\s*$", str(c or "").strip())
                if hit:
                    count = int(hit.group(1))
        derived = 0
        for r_no, row, name in _data_rows(rows, h, name_col):
            q = num(row[qcol]) if qcol is not None and qcol < len(row) else None
            if not q and pcol is not None and count and pcol < len(row) and num(row[pcol]):
                q = num(row[pcol]) * count
                derived += 1
            batch = row[bcol] if bcol is not None and bcol < len(row) else None
            if isinstance(batch, float) and batch.is_integer():
                batch = int(batch)
            exp = row[ecol] if ecol is not None and ecol < len(row) else None
            line = Line(hub, "HUB", name, q or Decimal(0), "REAGENT",
                        f"{path.name} / {ws.title} row {r_no}",
                        batch_no=str(batch).strip().upper() if batch not in (None, "") else None,
                        expiry=exp.date() if isinstance(exp, dt.datetime) else None)
            if not q or q <= 0:
                line.problems.append("no quantity in the reagent sheet")
            out.append(line)
        if derived:
            notes.append(f"{path.name} / {ws.title}: QTY blank on {derived} line(s); used "
                         f"packs per vehicle x {count} (from the sheet title)")
    return out


def read_csv(path: str | None) -> list[dict]:
    if not path:
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(fh)]


# --------------------------------------------------------------------------- db reads
class Db:
    """Read-only queries. Every write goes through the API."""

    def __init__(self, session_factory):
        self.sf = session_factory

    async def all(self, sql: str, **params) -> list[dict]:
        stmt = text(sql)
        lists = [k for k, v in params.items() if isinstance(v, (list, tuple, set))]
        if lists:
            stmt = stmt.bindparams(*(bindparam(k, expanding=True) for k in lists))
            params = {k: (list(v) if k in lists else v) for k, v in params.items()}
        async with self.sf() as s:
            return [dict(r._mapping) for r in (await s.execute(stmt, params)).all()]

    async def one(self, sql: str, **params) -> dict | None:
        rows = await self.all(sql, **params)
        return rows[0] if rows else None


# --------------------------------------------------------------------------- plan
@dataclass
class Point:
    code: str
    name: str
    kind: str                    # MDP | LIP
    office_id: int | None
    exists: bool
    plate: str | None = None


async def build_plan(args, db: Db):
    data = Path(args.data_dir)
    notes: list[str] = []
    lines: list[Line] = []
    for path in sorted(data.glob("*.xlsx")):
        if path.name.startswith("~$"):
            continue
        if "agent" in path.name.lower():
            lines += read_reagent_workbook(path, notes)
            continue
        hub = next((k for k, h in HUBS.items() if h["file"] in path.name.lower()), None)
        if hub is None:
            notes.append(f"{path.name}: matches no hub, ignored")
            continue
        lines += read_hub_workbook(path, hub, notes)

    # items, by name; --items-map overrides
    master = await db.all(
        "SELECT id, code, name, is_batch_tracked, has_expiry, is_serial_tracked, "
        "is_imei_tracked FROM mst_items WHERE is_active=1")
    by_name: dict[str, list[dict]] = defaultdict(list)
    by_code = {}
    for it in master:
        by_name[name_key(it["name"])].append(it)
        by_code[it["code"]] = it
    override = {name_key(r["sheet_name"]): r["item_code"] for r in read_csv(args.items_map)
                if r.get("item_code")}
    default_batch = f"{TAG}-{args.date.replace('-', '')}"
    default_expiry = dt.date.fromisoformat(args.default_expiry) if args.default_expiry else None
    for ln in lines:
        code = override.get(name_key(ln.name))
        if code:
            ln.item = by_code.get(code)
            if ln.item is None:
                ln.problems.append(f"--items-map names {code}, which is not an active item")
        else:
            hits = by_name.get(name_key(ln.name), [])
            if len(hits) == 1:
                ln.item = hits[0]
            elif hits:
                ln.problems.append("name matches several items (" + ", ".join(
                    h["code"] for h in hits) + "): name one in --items-map")
            else:
                ln.problems.append("no item with this name in the item master")
        it = ln.item
        if not it:
            continue
        if it["is_serial_tracked"] or it["is_imei_tracked"]:
            ln.problems.append(f"{it['code']} is serial/IMEI tracked and the sheets carry no serials")
        if ln.kind != "REAGENT":
            ln.batch_no = default_batch if it["is_batch_tracked"] else None
            ln.expiry = default_expiry if it["has_expiry"] else None
        if it["is_batch_tracked"] and not ln.batch_no:
            ln.problems.append(f"{it['code']} is batch tracked and the sheet has no batch")
        if it["has_expiry"] and not ln.expiry:
            ln.problems.append(f"{it['code']} needs an expiry date (pass --default-expiry)")

    # stocking points
    plates_override = {(r["hub"].upper(), plate_key(r["sheet_plate"])): r["office_id"]
                       for r in read_csv(args.plates_map) if r.get("office_id")}
    offices = await db.all("SELECT id, name FROM hcm_offices WHERE name LIKE '%MMU%'")
    office_by_plate: dict[str, list[dict]] = defaultdict(list)
    for o in offices:
        hit = OFFICE_PLATE_RE.search((o["name"] or "").replace(" ", "").upper().split("-")[-1])
        if hit:
            office_by_plate[hit.group(1)].append(o)
    existing = {r["code"] for r in await db.all("SELECT code FROM whs_warehouses")}

    hub_points: dict[str, Point] = {}
    vehicle_points: dict[tuple[str, str], Point] = {}
    for hub in sorted({ln.hub for ln in lines}):
        found = await db.all("SELECT id, name FROM hcm_offices WHERE name LIKE :n",
                             n=HUBS[hub]["office"])
        if len(found) == 1:
            o = found[0]
            hub_points[hub] = Point(f"MDP-{o['id']}", f"{o['name']} - MDP", "MDP", o["id"], False)
        else:
            if len(found) > 1:
                notes.append(f"{hub}: {len(found)} HCM offices match {HUBS[hub]['office']}; "
                             "using a hand-made warehouse")
            hub_points[hub] = Point(f"HUB-{hub}", f"{hub.replace('_', ' ')} HUB - MDP", "MDP",
                                    None, False)
        hub_points[hub].exists = hub_points[hub].code in existing
    for ln in lines:
        if ln.kind != "VEHICLE" or any("second column" in p for p in ln.problems):
            continue
        key = (ln.hub, plate_key(ln.dest))
        if key in vehicle_points:
            continue
        office_id = plates_override.get(key)
        if office_id:
            o = await db.one("SELECT id, name FROM hcm_offices WHERE id=:i", i=int(office_id))
            pick = [o] if o else []
        else:
            hits = office_by_plate.get(plate_key(ln.dest), [])
            pick = [o for o in hits if "104" in o["name"]] or hits
        if len(pick) == 1:
            o = pick[0]
            p = Point(f"LIP-{o['id']}", f"{o['name']} - LIP", "LIP", o["id"], False,
                      plate=plate_key(ln.dest))
        else:
            p = Point(f"LIP-{plate_key(ln.dest)}", f"{plate_key(ln.dest)} - LIP", "LIP", None,
                      False, plate=plate_key(ln.dest))
        p.exists = p.code in existing
        vehicle_points[key] = p
    return lines, notes, hub_points, vehicle_points


# --------------------------------------------------------------------------- api
class ApiError(RuntimeError):
    pass


class Api:
    def __init__(self, client):
        self.c = client

    async def __call__(self, method: str, url: str, **kw):
        r = await self.c.request(method, url, **kw)
        if r.status_code >= 400:
            try:
                msg = r.json().get("error") or r.text
            except Exception:
                msg = r.text
            raise ApiError(f"{method} {url} -> {r.status_code}: {msg}")
        return r.json() if r.content else None


def placeholder_png(lines: list[str]) -> bytes:
    """An image that says what it is. Pillow draws the words when installed; without
    it the image is blank and the file name carries them."""
    try:
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (1000, 60 + 40 * len(lines)), "white")
        draw = ImageDraw.Draw(im)
        for i, t in enumerate(lines):
            draw.text((24, 24 + 40 * i), t, fill="black")
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()
    except Exception:
        w, h = 200, 60
        raw = b"".join(b"\x00" + b"\xff\xff\xff" * w for _ in range(h))

        def chunk(tag, data):
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-")[:60]


# --------------------------------------------------------------------------- feeder
class Feeder:
    def __init__(self, api: Api, db: Db, ctx: dict):
        self.api, self.db, self.ctx = api, db, ctx
        self.day = ctx["date"].isoformat()

    @staticmethod
    def log(msg: str) -> None:
        print(f"    {msg}", flush=True)

    async def ensure_warehouse(self, p: Point) -> int:
        row = await self.db.one("SELECT id FROM whs_warehouses WHERE code=:c", c=p.code)
        if row:
            return row["id"]
        body = {"code": p.code, "name": p.name, "warehouse_type": p.kind, "is_active": True}
        if p.office_id:
            body["office_id"] = int(p.office_id)
        made = await self.api("POST", "/api/warehouse/warehouses", json=body)
        self.log(f"created warehouse {p.code}  {p.name}")
        return made["id"]

    # ---- inward
    async def run_grn(self, hub: str, lines: list[tuple[int, str | None, dt.date | None, Decimal]],
                      cold_items: set[int]) -> None:
        """One GRN for what the sheets list; a later run raises another (GRN:2, :3, ...)
        for whatever the earlier ones did not receive - an item added to the master
        after the first run, say - so a hub can be topped up without touching what
        is already booked in."""
        tag = f"[{TAG}:{hub}:GRN"
        docs = await self.db.all(
            "SELECT id FROM inb_receipts WHERE remarks LIKE :t AND status <> 'CANCELLED' "
            "ORDER BY id", t=f"%{tag}%")
        for d in docs:
            await self._drive_grn(d["id"], cold_items)
        received: dict[int, Decimal] = defaultdict(Decimal)
        if docs:
            for row in await self.db.all(
                    "SELECT item_id, SUM(received_qty) q FROM inb_receipt_items "
                    "WHERE receipt_id IN :ids GROUP BY item_id", ids=[d["id"] for d in docs]):
                received[row["item_id"]] = Decimal(row["q"])
        items = []
        for item_id, batch, expiry, qty in lines:
            take = min(qty, max(Decimal(0), qty - received[item_id]))
            received[item_id] -= qty - take        # what an earlier line of this item used up
            if take <= 0:
                continue
            # A GRN may not carry one item + batch twice, so a quantity split to keep
            # each put-away under CHUNK coded units takes a batch suffix per piece.
            # An item with no batch cannot be split that way and goes in whole.
            left, piece = take, 0
            while left > 0:
                piece += 1
                part = min(left, Decimal(CHUNK)) if batch else left
                items.append({"item_id": item_id, "received_qty": str(part),
                              "accepted_qty": str(part),
                              "batch_no": batch if piece == 1 or not batch else f"{batch}-{piece}",
                              "expiry_date": expiry.isoformat() if expiry else None})
                left -= part
        if not items:
            return
        label = f"{tag}]" if not docs else f"{tag}:{len(docs) + 1}]"
        rec = await self.api("POST", "/api/warehouse/receipts", json={
            "receipt_type": "DIRECT", "grn_date": self.day,
            "warehouse_id": self.ctx["source_id"], "project_id": self.ctx["project_id"],
            "organization_id": self.ctx["organization_id"],
            "remarks": f"Hub dispatch back-load {label}", "items": items})
        self.log(f"GRN {rec['grn_no']} created, {len(items)} line(s)")
        await self._drive_grn(rec["id"], cold_items)

    async def _drive_grn(self, rid: int, cold_items: set[int]) -> None:
        for _ in range(6):
            rec = await self.api("GET", f"/api/warehouse/receipts/{rid}")
            status = rec["status"]
            if status == "COMPLETED":
                self.log(f"GRN {rec['grn_no']} COMPLETED")
                return
            if status in ("DRAFT", "GATE_ENTRY"):
                await self.api("POST", f"/api/warehouse/receipts/{rid}/submit")
            elif status == "PENDING_QC":
                await self._pass_inbound_qc(rec)
            elif status in ("QC_PASSED", "PARTIALLY_RECEIVED"):
                await self._put_away(rec, cold_items)
            else:
                raise ApiError(f"GRN {rec['grn_no']} is {status}; finish or cancel it by hand")
        raise ApiError(f"GRN {rid} did not reach COMPLETED")

    async def _pass_inbound_qc(self, rec: dict) -> None:
        received = {l["id"]: l["received_qty"] for l in rec["items"]}
        for insp in await self.db.all(
                "SELECT id FROM inb_inspections WHERE receipt_id=:r AND status IN "
                "('DRAFT','IN_PROGRESS')", r=rec["id"]):
            d = await self.api("GET", f"/api/warehouse/inspections/{insp['id']}")
            await self.api("PUT", f"/api/warehouse/inspections/{insp['id']}", json={
                "inspection_date": self.day, "receipt_id": rec["id"],
                "warehouse_id": rec["warehouse_id"], "remarks": f"{TAG}: passed in back-load",
                "items": [{"id": l["id"], "receipt_item_id": l["receipt_item_id"],
                           "item_id": l["item_id"], "batch_no": l["batch_no"],
                           "inspected_qty": received[l["receipt_item_id"]],
                           "accepted_qty": received[l["receipt_item_id"]],
                           "rejected_qty": 0, "result": "PASSED",
                           "serial_numbers": l.get("serial_numbers")} for l in d["items"]]})
            await self.api("POST", f"/api/warehouse/inspections/{insp['id']}/complete")
            self.log(f"QC {d.get('inspection_no')} passed")

    async def _put_away(self, rec: dict, cold_items: set[int]) -> None:
        tasks = await self.db.all(
            "SELECT id, item_id, qty FROM whs_warehouse_items WHERE grn_id=:g "
            "AND status IN ('pending','in_progress')", g=rec["id"])
        for t in tasks:
            bin_id = self.ctx["cold_bin"] if t["item_id"] in cold_items else self.ctx["put_bin"]
            await self.api("POST", f"/api/warehouse/putaways/{t['id']}/confirm",
                           json={"actual_bin_id": bin_id, "qty": str(t["qty"])})
        self.log(f"put away {len(tasks)} task(s)")

    # ---- outward legs
    async def run_leg(self, hub: str, leg: str, src_id: int, dest_id: int,
                      want: dict[int, Decimal], vehicle: str | None) -> None:
        prefix = f"[{TAG}:{hub}:{leg}:"
        docs = await self.db.all(
            "SELECT id, status FROM out_issues WHERE remarks LIKE :t ORDER BY id", t=f"%{prefix}%")
        live = [d for d in docs if d["status"] not in DEAD]
        for d in live:
            await self.drive_issue(d["id"], vehicle)
        sent: dict[int, Decimal] = defaultdict(Decimal)
        if live:
            for row in await self.db.all(
                    "SELECT item_id, SUM(requested_qty) q FROM out_issue_items "
                    "WHERE issue_id IN :ids GROUP BY item_id", ids=[d["id"] for d in live]):
                sent[row["item_id"]] = Decimal(row["q"])
        left = {i: q - sent[i] for i, q in want.items() if q - sent[i] > 0}
        n = len(docs)
        while left:
            n += 1
            room, take = Decimal(CHUNK), {}
            for item_id in sorted(left):
                if room <= 0:
                    break
                take[item_id] = min(left[item_id], room)
                room -= take[item_id]
            lines = await self._fefo(src_id, take)
            iss = await self.api("POST", "/api/warehouse/issues", json={
                "issue_type": "DIRECT", "issue_date": self.day, "warehouse_id": src_id,
                "project_id": self.ctx["project_id"],
                "organization_id": self.ctx["organization_id"],
                "destination_warehouse_id": dest_id, "issued_to_id": self.ctx["issued_to_id"],
                "vehicle_number": vehicle,
                "remarks": f"Hub dispatch back-load {prefix}{n}]", "items": lines})
            self.log(f"issue {iss['issue_no']} created ({leg} part {n}, {len(lines)} line(s))")
            await self.drive_issue(iss["id"], vehicle)
            for item_id, part in take.items():
                left[item_id] -= part
                if left[item_id] <= 0:
                    del left[item_id]

    async def _fefo(self, wh_id: int, want: dict[int, Decimal]) -> list[dict]:
        sources = await self.api("POST", "/api/warehouse/issues/stock-sources/fetch", json={
            "warehouse_id": wh_id, "item_ids": list(want), "project_id": self.ctx["project_id"]})
        lines, short = [], []
        for item_id, qty in want.items():
            left = qty
            for s in (s for s in sources if s["item_id"] == item_id):
                # Whole units only: an item counted in NOS refuses 16.98, and older stock
                # rows can carry a fraction.
                take = min(left, Decimal(str(s["drawable_qty"])).to_integral_value(rounding="ROUND_FLOOR"))
                if take <= 0:
                    continue
                lines.append({"item_id": item_id, "bin_id": s["bin_id"], "batch_id": s["batch_id"],
                              "batch_no": s["batch_no"], "requested_qty": str(take),
                              "issued_qty": str(take)})
                left -= take
                if left <= 0:
                    break
            if left > 0:
                short.append(f"item {item_id} short by {left}")
        if short:
            raise ApiError(f"not enough free stock at warehouse {wh_id}: " + "; ".join(short))
        return lines

    async def drive_issue(self, issue_id: int, vehicle: str | None) -> None:
        for _ in range(12):
            iss = await self.api("GET", f"/api/warehouse/issues/{issue_id}")
            # The issue detail the API serves does not carry the outward QC status.
            row = await self.db.one("SELECT qc_status FROM out_issues WHERE id=:i", i=issue_id)
            st, qc = iss["status"], (row or {}).get("qc_status")
            if st in DONE_ISSUE:
                self.log(f"{iss['issue_no']} {st}")
                return
            if st in DEAD:
                raise ApiError(f"{iss['issue_no']} is {st}")
            if st == "DRAFT":
                await self.api("POST", f"/api/warehouse/issues/{issue_id}/submit")
            elif st == "PENDING_APPROVAL":
                await self.api("POST", f"/api/warehouse/issues/{issue_id}/approve",
                               json={"comments": f"{TAG} back-load"})
            elif st == "APPROVED":
                await self.api("POST", f"/api/warehouse/issues/{issue_id}/issue")
            elif st == "ISSUED" and qc in ("PENDING", "IN_PROGRESS"):
                await self._pass_outward_qc(iss)
            elif st == "ISSUED":
                await self._consign_and_send(iss, vehicle)
            elif st == "DISPATCHED":
                await self._acknowledge(iss)
            else:
                raise ApiError(f"{iss['issue_no']} is {st}/{qc}; not a status this script moves")
        raise ApiError(f"issue {issue_id} did not settle")

    async def _pass_outward_qc(self, iss: dict) -> None:
        by_line = {l["id"]: l for l in iss["items"]}
        sheets = await self.db.all(
            "SELECT id FROM whs_inspections WHERE issue_id=:i AND status IN ('DRAFT','IN_PROGRESS')",
            i=iss["id"])
        if not sheets:
            made = await self.api("POST", "/api/warehouse/outbound-inspections",
                                  json={"inspection_date": self.day, "issue_id": iss["id"]})
            sheets = [{"id": made["id"]}]
        for sheet in sheets:
            d = await self.api("GET", f"/api/warehouse/outbound-inspections/{sheet['id']}")
            await self.api("PUT", f"/api/warehouse/outbound-inspections/{sheet['id']}", json={
                "inspection_date": self.day, "issue_id": iss["id"],
                "warehouse_id": iss["warehouse_id"], "remarks": f"{TAG}: passed in back-load",
                "items": [{"id": l["id"], "issue_item_id": l["issue_item_id"], "item_id": l["item_id"],
                           "batch_no": l["batch_no"],
                           "inspected_qty": by_line[l["issue_item_id"]]["issued_qty"],
                           "accepted_qty": by_line[l["issue_item_id"]]["issued_qty"],
                           "rejected_qty": 0, "result": "PASSED",
                           "serial_numbers": by_line[l["issue_item_id"]].get("serial_numbers") or None}
                          for l in d["items"]]})
            await self.api("POST", f"/api/warehouse/outbound-inspections/{sheet['id']}/complete")

    async def _consign_and_send(self, iss: dict, vehicle: str | None) -> None:
        con = await self.db.one(
            "SELECT d.id, d.status FROM out_dispatch_sources s JOIN out_dispatches d "
            "ON d.id=s.dispatch_id WHERE s.issue_id=:i AND d.status <> 'CANCELLED' "
            "ORDER BY d.id DESC", i=iss["id"])
        if con is None:
            made = await self.api("POST", "/api/warehouse/consignments", json={
                "issue_id": iss["id"], "dispatch_type": "TRANSFER", "dispatch_date": self.day,
                "to_warehouse_id": iss["destination_warehouse_id"],
                "project_id": self.ctx["project_id"],
                "expected_delivery_from": self.day, "expected_delivery": self.day,
                "remarks": f"{TAG} back-load",
                "packages": [{"package_no": "1", "package_type": "BOX", "items": [
                    {"issue_id": iss["id"], "issue_item_id": l["id"], "item_id": l["item_id"],
                     "batch_id": l["batch_id"], "quantity": l["issued_qty"],
                     "serial_numbers": l.get("serial_numbers") or []} for l in iss["items"]]}]})
            con = {"id": made["id"]}
            self.log(f"consignment {made['dispatch_no']} {made['status']}")
        handover = {"handed_over_by_name": self.ctx["handover_name"],
                    "handed_over_employee_id": self.ctx["handover_emp"],
                    "handed_over_phone": self.ctx["handover_phone"]}
        tr = await self.db.one(
            "SELECT id, status FROM lgs_transport_requests WHERE dispatch_id=:d "
            "AND status NOT IN ('CANCELLED','REJECTED') ORDER BY id DESC", d=con["id"])
        if tr is None:
            made = await self.api("POST", "/api/transport/dispatch-consignment", json={
                "mode": "DIRECT", "dispatch_id": con["id"], "source_type": "CONSIGNMENT",
                "source_id": con["id"], "tr_date": self.day,
                "project_id": self.ctx["project_id"], "project_name": self.ctx["project_name"],
                "vehicle_number": vehicle, "expected_delivery_from": self.day,
                "expected_delivery": self.day, "remarks": f"{TAG} back-load",
                "release_now": True, **handover})
            tr = {"id": made["id"], "status": made["status"]}
            self.log(f"shipment {made['tr_no']} {made['status']}")
        for _ in range(3):
            if tr["status"] == "PENDING_APPROVAL":
                made = await self.api("POST", f"/api/transport/{tr['id']}/approve",
                                      json={"comments": f"{TAG} back-load"})
            elif tr["status"] == "READY":
                made = await self.api("POST", f"/api/transport/{tr['id']}/dispatch", json=handover)
            else:
                break
            tr = {"id": made["id"], "status": made["status"]}
        if tr["status"] not in ("IN_TRANSIT", "DELIVERED", "ACKNOWLEDGED", "CLOSED"):
            raise ApiError(f"shipment {tr['id']} stopped at {tr['status']}")

    async def _acknowledge(self, iss: dict) -> None:
        base = f"/api/warehouse/acknowledgements/direct-issues/{iss['id']}"
        have = {a.get("doc_category") for a in (await self.api("GET", f"{base}/attachments") or [])}

        async def attach(category: str, name: str, words: list[str]) -> None:
            if category not in have:
                await self.api("POST", f"{base}/attachments", params={"doc_category": category},
                               files={"file": (name, placeholder_png(words), "image/png")})

        head = ["BACKFILL - NO PHOTO TAKEN",
                f"Loaded from the hub dispatch sheets by {TAG} on {dt.date.today()}",
                f"{iss['issue_no']} -> {iss.get('destination_warehouse_name') or ''}"]
        # The file name is written to the audit log's 50-character entity_no, so it is
        # kept short; the image itself carries the issue and item.
        await attach("RECEIPT_PHOTO", f"BACKFILL-NO-PHOTO-{iss['id']}.png", head)
        for l in iss["items"]:
            await attach(f"RECEIPT_PHOTO::I-{l['id']}-0",
                         f"BACKFILL-NO-PHOTO-{slug(l.get('item_code') or str(l['item_id']))[:20]}.png",
                         head[:2] + [f"{l.get('item_name')}  x {l['issued_qty']}"])
        await self.api("POST", f"{base}/acknowledge", json={
            "lines": [{"indent_item_id": l["id"], "received_quantity": float(l["issued_qty"])}
                      for l in iss["items"]],
            "condition": "GOOD",
            "remarks": f"Back-loaded from the hub dispatch sheets ({TAG}); no physical count recorded"})


async def feed_hub(feeder: Feeder, hub: str, good: list[Line], hub_point: Point,
                   vehicle_points: dict) -> None:
    hub_id = await feeder.ensure_warehouse(hub_point)
    lips: dict[str, tuple[int, Point]] = {}
    for ln in good:
        if ln.kind == "VEHICLE":
            p = vehicle_points[(hub, plate_key(ln.dest))]
            if p.code not in lips:
                lips[p.code] = (await feeder.ensure_warehouse(p), p)

    receive: dict[tuple, Decimal] = defaultdict(Decimal)
    cold: set[int] = set()
    to_hub: dict[int, Decimal] = defaultdict(Decimal)
    for ln in good:
        receive[(ln.item["id"], ln.batch_no, ln.expiry)] += ln.qty
        to_hub[ln.item["id"]] += ln.qty
        if ln.kind == "REAGENT":
            cold.add(ln.item["id"])
    await feeder.run_grn(hub, [(i, b, e, q) for (i, b, e), q in receive.items()], cold)
    await feeder.run_leg(hub, "TO-HUB", feeder.ctx["source_id"], hub_id, dict(to_hub), None)
    for code, (lip_id, p) in sorted(lips.items()):
        want: dict[int, Decimal] = defaultdict(Decimal)
        for ln in good:
            if ln.kind == "VEHICLE" and vehicle_points[(hub, plate_key(ln.dest))].code == code:
                want[ln.item["id"]] += ln.qty
        await feeder.run_leg(hub, f"TO-{p.plate}", hub_id, lip_id, dict(want), p.plate)


async def reconcile(db: Db, hub: str, good: list[Line], hub_point: Point, vehicle_points) -> None:
    """Sheet quantity per destination vs what its acknowledged issues delivered."""
    rows = await db.all(
        "SELECT i.issue_no, w.code, i.status, it.item_id, SUM(it.issued_qty) q "
        "FROM out_issues i JOIN out_issue_items it ON it.issue_id=i.id "
        "JOIN whs_warehouses w ON w.id=i.destination_warehouse_id "
        "WHERE i.remarks LIKE :t AND i.status NOT IN ('CANCELLED','REJECTED') "
        "GROUP BY i.issue_no, w.code, i.status, it.item_id", t=f"%[{TAG}:{hub}:%")
    got: dict[tuple[str, int], Decimal] = defaultdict(Decimal)
    for r in rows:
        if r["status"] in DONE_ISSUE:
            got[(r["code"], r["item_id"])] += Decimal(r["q"])
    expect: dict[tuple[str, int], Decimal] = defaultdict(Decimal)
    for ln in good:
        expect[(hub_point.code, ln.item["id"])] += ln.qty
        if ln.kind == "VEHICLE":
            expect[(vehicle_points[(hub, plate_key(ln.dest))].code, ln.item["id"])] += ln.qty
    off = [k for k in set(expect) | set(got) if expect[k] != got[k]]
    open_docs = sorted({r["issue_no"] for r in rows if r["status"] not in DONE_ISSUE})
    points = len({k[0] for k in expect})
    print(f"   check {hub}: {points} point(s), {len(expect)} point-item pair(s): "
          + ("all delivered and acknowledged" if not off and not open_docs else
             f"{len(off)} differ, open issues {open_docs[:6]}"))


# --------------------------------------------------------------------------- main
async def resolve_context(args, db: Db) -> dict:
    actor = await db.one("SELECT id, full_name FROM hcm_employees WHERE emp_code=:c", c=args.as_user)
    if not actor:
        sys.exit(f"--as {args.as_user}: no such employee code")
    issued = actor if not args.issued_to else await db.one(
        "SELECT id, full_name FROM hcm_employees WHERE emp_code=:c", c=args.issued_to)
    if not issued:
        sys.exit(f"--issued-to {args.issued_to}: no such employee code")
    src = await db.one("SELECT id, name FROM whs_warehouses WHERE code=:c", c=args.source)
    if not src:
        sys.exit(f"--source {args.source}: no such warehouse code")
    project = await db.one("SELECT id, name FROM mst_projects WHERE code=:c", c=args.project)
    if not project:
        sys.exit(f"--project {args.project}: no such project code")
    org = await db.one("SELECT id FROM mst_organizations WHERE code=:c", c=args.organization)
    if not org:
        sys.exit(f"--organization {args.organization}: no such organisation code")
    bins = {r["code"]: r["id"] for r in await db.all(
        "SELECT id, code FROM whs_warehouse_locations WHERE warehouse_id=:w AND is_active=1",
        w=src["id"])}
    for flag, code in (("--putaway-location", args.putaway_location),
                       ("--cold-location", args.cold_location)):
        if code not in bins:
            sys.exit(f"{flag} {code}: not a location of {src['name']} "
                     f"(it has: {', '.join(sorted(bins))})")
    if args.apply and not re.fullmatch(r"\d{10}", args.handover_phone or ""):
        sys.exit("--apply needs --handover-phone: the 10-digit mobile of whoever hands the goods "
                 "over (the gate refuses a release without one)")
    print(f"acting as {actor['full_name']} | source {src['name']} | project {project['name']} | "
          f"put-away {args.putaway_location}, reagents {args.cold_location} | date {args.date}")
    return {"actor_id": actor["id"], "issued_to_id": issued["id"], "source_id": src["id"],
            "project_id": project["id"], "project_name": project["name"],
            "organization_id": org["id"], "put_bin": bins[args.putaway_location],
            "cold_bin": bins[args.cold_location], "date": dt.date.fromisoformat(args.date),
            "handover_name": args.handover_name or actor["full_name"],
            "handover_emp": args.handover_emp or args.as_user,
            "handover_phone": args.handover_phone}


def print_preview(hub: str, mine: list[Line], hub_point: Point, vehicle_points) -> None:
    good = [ln for ln in mine if not ln.problems]
    bad = [ln for ln in mine if ln.problems]
    print(f"\n== {hub}")
    print(f"   hub   {hub_point.code:<22} {hub_point.name}  "
          f"[{'exists' if hub_point.exists else 'WILL CREATE'}]")
    points = {}
    for ln in good:
        if ln.kind == "VEHICLE":
            p = vehicle_points[(hub, plate_key(ln.dest))]
            points[p.code] = (p, ln.dest)
    for code, (p, sheet) in sorted(points.items()):
        why = "" if p.office_id else f"  (no HCM office named for {sheet})"
        print(f"   lip   {code:<22} {p.name}  [{'exists' if p.exists else 'WILL CREATE'}]{why}")
    keep = sum(ln.qty for ln in good if ln.kind != "VEHICLE")
    send = sum(ln.qty for ln in good if ln.kind == "VEHICLE")
    print(f"   {len(good)} line(s) to load: {keep} unit(s) stay at the hub, {send} go on to "
          f"{len(points)} vehicle(s)")
    if bad:
        by_problem: dict[str, set[str]] = defaultdict(set)
        for ln in bad:
            for problem in ln.problems:
                by_problem[problem].add(ln.name)
        print(f"   {len(bad)} line(s) LEFT OUT:")
        for problem, names in sorted(by_problem.items()):
            print(f"     - {problem}: {', '.join(sorted(names))}")


async def main(args) -> int:
    logging.disable(logging.WARNING)
    from app.core.database import SessionLocal
    db = Db(SessionLocal)
    lines, notes, hub_points, vehicle_points = await build_plan(args, db)
    chosen = [h.upper() for h in args.hub] if args.hub else sorted(hub_points)
    unknown = [h for h in chosen if h not in HUBS]
    if unknown:
        sys.exit(f"unknown hub(s): {', '.join(unknown)}; known: {', '.join(sorted(HUBS))}")
    for n in notes:
        print("note:", n)
    ctx = await resolve_context(args, db)
    plans = {}
    for hub in chosen:
        mine = [ln for ln in lines if ln.hub == hub]
        plans[hub] = [ln for ln in mine if not ln.problems]
        print_preview(hub, mine, hub_points[hub], vehicle_points)

    if not args.apply:
        print("\nPREVIEW ONLY - nothing written. Add --apply (and --handover-phone) to load.")
        return 0

    import httpx
    from app.core.security import create_access_token
    from app.main import app
    token = create_access_token(ctx["actor_id"], {"position_id": None})
    failed = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local",
                                 headers={"Authorization": f"Bearer {token}"}, timeout=None) as client:
        feeder = Feeder(Api(client), db, ctx)
        for hub in chosen:
            if not plans[hub]:
                continue
            print(f"\n>> {hub}")
            try:
                await feed_hub(feeder, hub, plans[hub], hub_points[hub], vehicle_points)
            except ApiError as exc:
                failed.append(hub)
                print(f"    FAILED: {exc}\n    Fix the cause and run the same command again; "
                      "finished documents are kept and continued.")
    print("\n== Result")
    for hub in chosen:
        if plans[hub]:
            await reconcile(db, hub, plans[hub], hub_points[hub], vehicle_points)
    return 1 if failed else 0


async def _run(args) -> int:
    try:
        return await main(args)
    finally:
        from app.core.database import engine
        await engine.dispose()


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", required=True, help="folder holding the hub .xlsx files")
    p.add_argument("--hub", action="append", help=f"only this hub (repeatable): {', '.join(HUBS)}")
    p.add_argument("--apply", action="store_true", help="write; without it this is a preview")
    p.add_argument("--as", dest="as_user", default="admin", help="employee code that acts")
    p.add_argument("--issued-to", help="employee code the issues are issued to (default --as)")
    p.add_argument("--source", default="WH-1549", help="source warehouse code (CENTRAL WAREHOUSE-1)")
    p.add_argument("--project", default="AP-104-MMU", help="project code (mst_projects.code)")
    p.add_argument("--organization", default="BHS", help="organisation code")
    p.add_argument("--putaway-location", default="UNLOCATED", help="location code at --source")
    p.add_argument("--cold-location", default="1F-COLD", help="location code for reagents")
    p.add_argument("--date", default=dt.date.today().isoformat(), help="document date YYYY-MM-DD")
    p.add_argument("--default-expiry", help="expiry YYYY-MM-DD for non-reagent items that need one")
    p.add_argument("--items-map", help="CSV sheet_name,item_code for names that do not match")
    p.add_argument("--plates-map", help="CSV hub,sheet_plate,office_id for mistyped vehicle numbers")
    p.add_argument("--handover-name", help="who hands the goods over (default: --as)")
    p.add_argument("--handover-emp", help="their employee code (default: --as)")
    p.add_argument("--handover-phone", help="their 10-digit mobile; required with --apply")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(parse_args())))
