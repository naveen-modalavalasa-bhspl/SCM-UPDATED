# Plan: brand change, item-wise serial / IMEI checks, brand permission

Date: 2026-12-13 · Status: IMPLEMENTED, one branch per part:

| Part | Branch |
|---|---|
| E. Every stock step happens once | `fix/stock-steps-run-once` |
| B. Serial / IMEI item-wise | `fix/item-wise-serial-checks` |
| A. Monthly allocation brand change | `fix/monthly-allocation-brand-change` |
| D. Stock Balance / Ledger by brand | `feat/stock-brand-view` |
| C. Brand permission per document | `feat/brand-picker-permissions` (built on A) |

Changes from the plan while building: there is no `material_request.change_brand` (no
MR door names a brand); the ledger safety net (E layer 5) was not built, because
`move_stock` does not know the document line and a per-document check would refuse
legitimate multi-line postings — the row locks cover it.

Five pieces of work:

- **A.** Monthly indents can't change brand at allocation (normal indents can).
- **B.** Serial / IMEI checks: make them **item-wise everywhere**, like the GRN already is.
  IMEIs are checked against the item's whole stock, the same as serials.
- **C.** A new permission: "may pick / change brand", one per document.
- **D.** Stock Balance and Stock Ledger show the brand: a new Brand view tab, a brand column,
  and item + brand filters.
- **E.** Every stock step happens once: GRN, inward QC, putaway, material issue, outward QC
  and acknowledgement must not run twice when pressed twice at the same moment.

---

## A. Monthly indents: allow brand change at allocation

### The problem

| | Normal indent | Monthly indent |
|---|---|---|
| Allocation screen | Has a brand picker, "Other brands in stock", reason box | **No brand anywhere** |
| Stock shown | Per brand | All brands added together |
| What is saved | Item, warehouse, qty, **brand** | Item, warehouse, qty only |

Because no brand is sent, the server uses the brand the indent asked for and checks stock of
**that brand only**.

**Example**
- August cycle: 20 × Mouse, asked brand **Logitech**.
- Warehouse: 0 Logitech, 30 Dell.
- The monthly screen says "30 available", so the storekeeper gives 20.
- Submit → refused: *"cannot allocate 20 — only 0 is free"*.
- There is no way to say "give Dell instead".
- On a normal indent: pick Dell, write "Logitech out of stock", submit → works.

### The fix

1. **Server:** the monthly demand list also returns the brand each indent asked for, and stock
   **per brand** per warehouse (the same figures the normal screen uses).
2. **Screen:** the monthly screen uses the **same brand picker** as the normal screen
   (`CombinationPicker`), the same "Other brands in stock" / "No brand recorded" chips and the
   same reason box. The brand rules move into one shared file used by both screens.
3. **Saving:** no change. The monthly save already accepts a brand and a reason. It just never
   received one.
4. **Monthly approval screen:** show the brand, and "asked Logitech → given Dell (reason)", so
   the approver sees the change before signing.

**Example after the fix:** the row reads "Mouse — asked Logitech × 20". The storekeeper picks
Dell, types the reason, gives 20 → saved. Each indent records "Dell, changed from Logitech",
and the approver sees it.

---

## B. Serial / IMEI: check item-wise everywhere

### The rule (one line)

> A serial or IMEI must be unique **within the same item**, never across all items.
> Two different items may share a number. The same item may not.

| Example | Allowed? |
|---|---|
| Charger `A1001` and Earphones `A1001` | ✅ Yes (different items) |
| Redmi phone `A1001` and Realme phone `A1001` | ✅ Yes (different items) |
| Two Redmi phones both `A1001` | ❌ No (same item) |
| Two Redmi phones both IMEI `861234500000011` | ❌ No (same item) |

The **GRN already works this way.** The places below don't. They look up a number without
saying which item, so with two items on `A1001` they mix the two up.

### How tracking works today (for context)

- Item master has two separate switches: **Has Serial** and **Has IMEI**. Both can be on.
- **GRN:** asks for whatever is switched on. Both on → serial and IMEI side by side for each
  unit.
- **After the GRN** (issue, QC, packing, receiving) units are picked by **one** number:
  - the serial, if "Has Serial" is on;
  - otherwise the IMEI.
  - The IMEI of a both-on item is only carried along and shown.

So an item with both switches on behaves like **serial only** after the GRN, and has all the
problems below.

### The example used below

One material issue from the central warehouse to an LIP:

| Item | Serial | IMEI | Batch |
|---|---|---|---|
| Redmi phone | `A1001` | `861234500000011` | `B-PHONE-07` |
| Charger | `A1001` | – | `B-CHARGER-02` |

### The problems, and what the item-wise check fixes

| # | Where | What goes wrong today | After the item-wise fix |
|---|---|---|---|
| 1 | **Consignment packing** | Both in one package → *"A1001 is already packed"* or *"not issued against this issue"* | Phone `A1001` and charger `A1001` both pack. Phone `A1001` twice is still refused |
| 2 | **Consignment form (screen)** | *"A1001 is selected in more than one package"* | The screen also counts per item. Message names the item: *"A1001 (Redmi phone) is in two packages"* |
| 3 | **Outward QC** | Only one of the two units appears. The other line shows *"no units to check"* and can't be passed | Both units appear, each under its own item |
| 4 | **Packing list IMEI** | The charger row shows the phone's IMEI `861234500000011` | Phone row shows its IMEI, charger row shows none |
| 5 | **Receiving GRN at the LIP** | Charger gets the phone's batch `B-PHONE-07` | Phone gets `B-PHONE-07`, charger gets `B-CHARGER-02` |
| 6 | **GRN: IMEI against the item's whole stock** | IMEI repeats are checked only inside the same GRN. A Redmi with an IMEI already in the Redmi's stock (from last week's GRN, any warehouse) is accepted again | Every IMEI is checked against **all stock of that item, at every warehouse**, exactly like serials already are: *"IMEI 861234500000011 is already recorded for Redmi phone at Central WH (GRN-31)"*. A Realme with the same IMEI is not blocked (different item). The same phone arriving on a transfer is accepted (it's the same unit landing) |

**More examples of the same problem**
- **Laptops and laptop bags** both numbered `L1`–`L5` on one issue: QC shows 5 units instead
  of 10. Fixed by #3.
- **Medicine strips `M100`** from two companies: one gets the other's batch and expiry at the
  receiving site. Fixed by #5.

### Left as it is for now: Scan

The Scan screen and label QR codes are not changed in this plan. Scanning a number shared by
two items still shows the first unit found. To be decided later.

### What stays the same

- The same item with a repeated serial or IMEI is still refused everywhere.
- Material issue, forwarding, stock audit and returns already check item-wise. They're
  untouched.

### Is that everything? Yes. Checklist of every place a serial / IMEI is looked up

| Place | Item-wise today? | Action |
|---|---|---|
| GRN serial check | ✅ | none |
| GRN IMEI check (against the item's whole stock) | ❌ only inside the same GRN | #6 |
| Material issue pick | ✅ | none |
| Outward QC | ❌ | #3 |
| Consignment packing (server) | ❌ | #1 |
| Consignment form (screen) | ❌ | #2 |
| Packing list IMEI | ❌ | #4 |
| Receiving GRN batch | ❌ | #5 |
| Forwarding to a lower point | ✅ | none |
| Stock audit / write-off | ✅ | none |
| Returns (rejected units) | ✅ | none |
| Scan / QR label | ❌ (no item known) | **left as it is for now** |

---

## C. Brand permission on every document

### What it means

For each document, the admin decides per role whether that person may **change the brand**
that came from the document before (or pick one where the document before said "Any").

- **Has the permission:** the brand picker works, as today.
- **Doesn't have it:** the brand is shown locked, and the **server refuses** a different brand
  even if someone bypasses the screen.

### The permissions

| Document | Permission | Example of what it controls |
|---|---|---|
| Indent / STR / monthly indent | Pick brand on indent | Requester picks "Logitech" on the form |
| Allocation (normal **and** monthly) | Change brand on allocation | Desk gives Dell instead of Logitech |
| Material request | Change brand on MR | Approver changes the MR line's brand |
| Requisition / consolidation | Change brand on requisition | Buyer changes brand while consolidating |
| RFQ | Change brand on RFQ | Buyer asks vendors for another brand |
| Quotation change request | Change brand on quote change | Buyer proposes another brand to the vendor |
| PO | Change brand on PO | Buyer orders Dell where the RFQ said Logitech |
| GRN | Change brand on GRN | Store books in another brand than the PO |
| Material issue | Change brand on issue | Store issues another brand than allocated |
| Return | Change brand on return | Store returns a different brand |

- **No permission needed:** consignment, outward QC, acknowledgement and delivery challan.
  They never choose a brand; they carry the issue's brand.
- **Suppliers** (quotation, despatch note) have no roles, so for them this is one setting:
  "Suppliers may change brand", **on** by default (today's behaviour).

### Nobody loses anything on the day it goes live

Each new permission is given automatically to everyone who can already create that document.
Example: everyone with "Create PO" gets "Change brand on PO". The admin then switches it off for
the roles that shouldn't have it.

### Example

- The admin removes "Change brand on PO" from the **Junior Buyer** role.
- The indent asked for Logitech; the RFQ and the quotation carried Logitech.
- The junior buyer opens the PO: the brand shows **Logitech 🔒**.
- Trying through the API with Dell → refused: *"You may not change the brand on a PO
  (Logitech → Dell)."*
- A senior buyer can still change it, and the PO records the change.

### How it's built (short)

- **One server check** used by every document: *same brand → OK; different brand and no
  permission → refuse.*
- **One screen rule:** the shared brand picker locks itself when the user lacks that
  document's permission.

---

## D. Stock Balance and Stock Ledger: show the brand

### What is there today

The database already records the brand on every stock row and every ledger row, so **no
database change is needed**. Only the screens ignore it.

| Screen | Today |
|---|---|
| Stock Balance → **Item overview** | One row per item per warehouse. All brands are added together |
| Stock Balance → **Lot detail** | One row per item + batch + storage location. If one lot holds two brands, it shows **two rows that look identical** (no brand column) |
| Stock Ledger | Every movement, with no brand column |
| Filters | Item filter exists, **no brand filter** anywhere |

**Example of today's confusion**
- Mouse, batch `B-11`, at Central WH › Rack R1 › Shelf 2: 6 Logitech + 4 Dell.
- Lot detail shows two rows "Mouse · B-11 · R1-Shelf 2", one saying 6 and one saying 4.
- Nobody can tell which is which.
- Item overview shows "Mouse 10" and hides that only 6 are Logitech.

### What changes

**1. Stock Balance gets a third tab: "Brand view"**

Tabs become: **Item overview | Brand view | Lot detail**.

| Tab | One row per | Example rows |
|---|---|---|
| Item overview (unchanged) | item + warehouse | Mouse · Central WH · **10** |
| **Brand view (new)** | item + warehouse + **brand** | Mouse · Central WH · Logitech · **6**<br>Mouse · Central WH · Dell · **4** |
| Lot detail (brand added) | item + batch + location + **brand** | Mouse · B-11 · R1 › Shelf 2 · Logitech · **6**<br>Mouse · B-11 · R1 › Shelf 2 · Dell · **4** |

Rules:
- **Same lot, different brand → always a separate row** with a Brand column. Same item, same
  batch, same storage location, different brand: two rows.
- **Stock booked in before brands were recorded** shows as **"No brand"**, its own row.
- **Variant / model**, where the item has them, show under the brand: "Dell · Wireless · M185".
- **Totals don't change**: the brand rows of an item always add up to the Item overview figure.
  Example: 6 + 4 = 10.
- Each brand row shows the same figures as today (on hand, reserved, available).
  Example: Logitech 6 on hand, 2 reserved, 4 free.
- **Item overview** also gets a small hint under the quantity: "2 brands". Clicking it opens
  Brand view filtered to that item.

**2. Stock Ledger gets a Brand column**

```
Date        Document      Item    Brand      Batch  Location       In   Out
12-12-2026  GRN-31        Mouse   Logitech   B-11   R1 › Shelf 2   6
12-12-2026  GRN-31        Mouse   Dell       B-11   R1 › Shelf 2   4
13-12-2026  WHI0040       Mouse   Dell       B-11   R1 › Shelf 2        2
```

A brand change shows clearly. Example: an indent asked for Logitech, Dell was given, so the
issue's ledger row says **Dell**.

**3. Filters on Stock Balance (all three tabs) and Stock Ledger**

- **Item filter:** search by item code or name (already there; kept and made the same on all
  screens).
- **Brand filter (new):** pick one or more brands, plus **"No brand"**.
  - Once an item is picked, the brand list shows only that item's brands.
  - Example: Item = Mouse → brands Logitech, Dell, No brand.
- Both filters work together. Example: *Item = Mouse, Brand = Dell* shows only Dell mice, in
  every tab and in the ledger.
- The summary tiles at the top (On hand, Reserved, In transit …) follow the filters, so
  "Brand = Dell" shows Dell's totals.
- **Export to Excel** includes the Brand column and respects the filters.

### How it's built (short)

- **Server:**
  - The stock list and the ledger list accept `brand_id` (several allowed, `0` = No brand)
    and return the brand name on every row.
  - A new grouped list for Brand view: item + warehouse + brand.
  - All of it reads the brand columns that already exist. No migration.
- **Screen:**
  - Brand column on Lot detail and Ledger.
  - New Brand view tab.
  - Brand filter, using the shared brand list so it shows the same names as everywhere else.

---

## E. Every stock step happens once, even when pressed twice at the same moment

### What happens today (checked in code)

Every step that moves stock or decides on goods does the same three things:
1. read the document;
2. check "is it still pending?";
3. do the work.

**The check in step 2 is there, but the document is never locked before it.** So two presses
arriving at the same moment both read "pending", and both do the work. The presses can come
from two people, one person double-clicking, or the browser retrying after a slow network.

| Step | Pending check today | Locked? | What happens on two presses at once |
|---|---|---|---|
| **GRN Submit** | Draft / Gate entry | ❌ | Stock added twice (warehouse with no locations), or **two sets of putaway tasks and QC sheets** |
| **Inward QC Complete** | Draft / In progress | ❌ | Accepted quantity written twice, **two putaway tasks** raised for the same accepted goods |
| **Putaway Confirm** | Pending / In progress | ❌ | **Stock placed on the shelf twice**: 10 received, 20 on the shelf |
| **Material issue: Issue from stock** | Approved and not yet posted | ❌ | **Stock taken off twice**: 10 issued, 20 gone from the shelf |
| **Outward QC Complete** | Draft / In progress | ❌ | Result applied twice, issue marked consignable twice |
| **Delivery Acknowledge** (receiving site) | Awaiting delivery | ❌ | **Stock credited twice** at the receiving point |
| **Two GRNs on one PO** | PO still owes the quantity | ❌ | Both read "PO owes 10", both receive 10: **20 received on a PO for 10** |
| **Two people editing one draft** (GRN, QC sheet, putaway) | – | – | The second save silently overwrites the first person's lines. Material issue already has a "changed by someone else" check; the others don't |

### Examples

**GRN:** Ravi and Sita press Submit on GRN-50 (10 Redmi) at the same millisecond.

| Time | Ravi | Sita |
|---|---|---|
| .001 | Presses Submit | Presses Submit |
| .002 | Reads GRN-50 → **Draft** ✅ | Reads GRN-50 → **Draft** ✅ (Ravi hasn't saved yet) |
| .003 | Raises putaway for 10 | Raises putaway for 10 |
| Result | | **Two putaway tasks for 10 each** → 20 can be shelved |

**QC:** the inspector double-clicks Complete on QC-19 (10 accepted). Both clicks pass, and two
putaway tasks of 10 are raised for 10 phones.

**Putaway:** the storekeeper presses Confirm on PUT-77 (10 Redmi to Rack R1) and the network
is slow, so the browser sends it again. Both pass, and Rack R1 shows 20 Redmi while 10 are
there.

**Material issue:** two floor in-charges press "Issue from stock" on WHI0040 (5 monitors)
together. Both pass, and the shelf loses 10 monitors for 5 sent.

**Acknowledgement:** the LIP requester taps Acknowledge twice on a slow phone. The LIP's stock
goes up by 2 × the delivery.

### The fix: one pattern, used on every step in the table

**1. Lock first, then check (the main fix)**

- Before the "still pending?" check, the server **locks** the document row (`SELECT … FOR
  UPDATE`):
  - the GRN for Submit;
  - the inspection for QC Complete (inward and outward);
  - the putaway task for Confirm;
  - the material issue for Issue from stock (each floor piece too);
  - the indent / consignment for Acknowledge.
- The second press **waits**, then reads the **new** status and stops.
- It is not shown as an error. It answers with the finished document and a message:
  *"PUT-77 was already confirmed by Ravi at 10:00:00. Nothing was moved again."*

| Time | Ravi | Sita |
|---|---|---|
| .001 | Confirm PUT-77 → **locks** it | Confirm PUT-77 → **waits** |
| .003 | Moves 10 to R1, marks Done, unlocks | |
| .004 | | Gets the lock, reads **Done** → *"already confirmed by Ravi"* |
| Result | **10 on R1** ✅ | nothing moved ✅ |

- **One shared helper** does this for every step: lock the row, re-read its status, and if it's
  already done, return the finished document with "already done by X at time".
  - Every step calls that same helper. No step writes its own version, so a new step can't
    forget it.
  - The helper lives in `core` / `shared`; the lead edits it.

**2. One press = one key (double-click and network retry)**

- Every button in the table (Submit, Complete, Confirm, Issue from stock, Acknowledge) sends a
  unique key for that press.
- The server remembers each key and its answer for 24 hours (a new small table
  `sys_idempotency_keys`, owned by the platform).
- The same key again gets the **same answer back**, and nothing runs again.
- A new press gets a new key, and layer 1 still protects it.
- The button shows "Working…" and stays disabled until the answer comes back. This is done
  once in the shared `Button`, so every screen gets it.

**3. "Changed by someone else" on draft saves**

- Material issue already does this (`expected_updated_at`). The plan adds it to GRN, inward
  QC sheet, outward QC sheet and putaway task.
- The form sends the time it last read the document. If someone saved in between, the save is
  refused: *"Sita changed QC-19 at 10:02. Reload to see her changes."* The form keeps the
  user's unsaved edits on screen.

**4. Shared quantities: lock what the quantity is counted from**

- **PO:** `_assert_po_fulfilment` locks the PO lines before working out "received so far".
  - Two GRNs on one PO: the second waits, then sees the first one's 10, and is refused with
    today's message: *"PO0013 line 1: only 0 left — REC0031 took 10"*.
- **Issue:** the same applies to two issues drawing from one allocation. The indent line is
  locked while "still owed" is worked out.

**5. Last safety net at the stock itself**

- Before `move_stock` posts a document line, it checks that this exact line hasn't already
  been posted. The check is one indexed look-up on the ledger: same document, same line, same
  direction.
- If it has, posting is refused and logged loudly.
- Layers 1–4 should mean this never triggers. It's there so that a step added later that
  forgets them still can't count stock twice.

### Example after the fix

The same five cases, all pressed twice together:

| Step | Result |
|---|---|
| GRN-50 Submit | One set of putaway tasks. Second press: "already submitted by Ravi" |
| QC-19 Complete | One putaway task of 10 |
| PUT-77 Confirm | 10 on Rack R1, one pair of ledger rows |
| WHI0040 Issue from stock | 5 monitors off the shelf, one ledger row |
| LIP Acknowledge | Stock credited once |

### Tests (one per step, fired together)

- GRN Submit ×2 → one Submitted, one "already submitted", one set of QC / putaway tasks.
- Inward QC Complete ×2 → one putaway task per accepted line.
- Putaway Confirm ×2 → stock placed once, one pair of ledger rows.
- Issue from stock ×2 (and on a floor piece) → stock taken once.
- Outward QC Complete ×2 → applied once.
- Acknowledge ×2 → credited once at the receiving point.
- Two GRNs on one PO line → one saved, the other refused with what's left.
- The same press key twice → the second gets the first answer, nothing runs.
- A draft saved by Sita, then Ravi saves from an older copy → "changed by Sita".
- The safety net: posting the same document line twice → refused.

---

## Order of work

| Step | What | Fixes |
|---|---|---|
| 1 | Do-it-once on every stock step: lock + press key + stale-save check + PO / indent lock + ledger safety net (E). Order: putaway, issue, acknowledge, GRN, inward QC, outward QC | Stock added or removed twice |
| 2 | Item-wise serial / IMEI fixes #1–#5 | Packing, QC, IMEI on packing list, receiving batch |
| 3 | GRN: IMEI checked against the item's whole stock (#6), plus a one-time report of existing repeats (preview only) | Duplicate phones |
| 4 | Monthly allocation brand change + approval display (A) | Monthly brand bug |
| 5 | Stock Balance Brand view + brand column on Lot detail and Ledger + item / brand filters (D) | Stock by brand |
| 6 | Brand permissions + server check + locked picker (C) | New rule |
| 7 | Supplier setting (C) | Suppliers |

Step 1 goes first: stock counted twice is the most expensive mistake to undo. Steps 2–4 fix
what is broken today. Step 5 makes stock by brand visible. Steps 6–7 are the new rule.

## Tests

- **Two items, same serial**, packed in one package → saves. Same item, same serial twice →
  refused.
- **Outward QC** shows both units. Receiving GRN gives each its own batch.
- **GRN:** an IMEI already in the same item's stock, at any warehouse → refused. The same IMEI
  on a different item → accepted. The same phone arriving on a transfer → accepted.
- **Stock Balance:** one lot holding 6 Logitech + 4 Dell → two rows in Lot detail and in Brand
  view; Item overview still 10. Brand filter "Dell" → only the 4, in every tab, the tiles and the
  export.
- **Ledger:** the brand column matches the stock row moved; the brand filter narrows the
  movements and the In / Out totals.
- **Monthly cycle:** Logitech asked, Dell given with a reason → saved and recorded as a change.
- **Brand permission:**
  - same brand → OK;
  - change without the permission → refused;
  - change with it → OK;
  - after going live, every role that could create the document still has it.
- Then `pytest` and `npm run build`.
