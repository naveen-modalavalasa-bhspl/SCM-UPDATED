import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Chip } from "@heroui/react";
import { AlertTriangle, ChevronDown, ChevronRight, Plus, Send, Trash2 } from "lucide-react";
import { Button, Can, Card, Input } from "@/shared/components";
import { LoadingRows } from "./PageStates";
import { splitQuantity } from "@/shared/quantity";
import { createAllocationsBatch, getBatchDemand } from "../api";
import { errorMessage } from "@/shared/api/errors";

/** Indents per request when a cycle is submitted (SCM_0146). Well under the server's
 *  200-document request limit, and short enough that no one request nears a timeout. */
const BATCH_CHUNK = 50;
// FIXED 2026-08-22 — a LIP is where stock ends up, not a shelf an indent is filled
// from. See warehouseTiers.ts for why both allocation screens needed this.
import { isChainPoint, orderPoints } from "../warehouseTiers";
import type {
  AllocationDecision, BatchDemandItem, BatchDemandLine,
} from "../types";
import {
  CombinationPicker, CombinationTag, combinationKey, combinationLabel, type CombinationValue, useMayPickBrand } from "@/shared/combination";
import { askedFor, combosAt, freeOf, isSubstitute, picked, type ShelfLine } from "../allocationBrand";
import { QuantityInput } from "@/shared/components/QuantityInput";

/**
 * The fulfilment queue turned on its side: one row per ITEM, not per indent.
 *
 * Nine hundred lab technicians raise nine hundred monthly indents. Deciding them one
 * at a time hides the only number that matters — that between them they want 4,000
 * gloves and the shelf holds 2,500. This groups the same rows the queue already shows,
 * so the storekeeper answers once per item instead of opening 900 screens.
 *
 * The split is a PROPOSAL, never a verdict: every line is editable, so the allocator
 * can overrule urgent-first when he knows better. Submitting still writes ONE
 * ALLOCATION PER INDENT through the same endpoint the single-indent screen posts to —
 * the batch is a faster way to fill the form in, not a different kind of document.
 */

/** How one item is being served: out of which shelves, and any hand-set shares. */
/** One "take this much, of this brand, out of this point" row (2026-12-13). */
interface Split {
  wh: string;
  qty: string;
  /** The brand this row gives. Unset = "as each indent asked": every line keeps the
   *  brand its indent named, and an Any line draws whatever the point holds — what
   *  this screen always did. Picked = the same choice the single-indent screen offers,
   *  recorded on each indent that asked for something else as a brand change. */
  combo?: CombinationValue;
  /** Why another brand than asked. Recorded on every changed line. */
  reason?: string;
}

interface ItemPlan {
  /** One rung per source warehouse, exactly like the single-indent allocation screen.
   *  Splitting across points is normal — no single store holds a month of demand. */
  splits: Split[];
  /** Lines the allocator typed over, as raw strings so a half-typed "1" on the way to
   *  "12" is not clamped out from under the cursor. */
  edited: Record<number, string>;
  /** Send what no shelf can cover to procurement.
   *
   *  The single-indent screen has never needed a flag: it posts a ZERO row for a line
   *  it is giving nothing to, and the backend turns the unservable part of it into a
   *  material request. This screen skipped those lines entirely, so a monthly cycle's
   *  out-of-stock demand was silently dropped — the indent was never even submitted.
   *
   *  A flag rather than always-on because one press here decides a whole cycle: an
   *  item nobody has looked at yet must not commit nine hundred indents to a purchase.
   *  Defaulted ON only when the shelves hold NOTHING, where procurement is the only
   *  possible answer and there is no quantity to type. */
  procure: boolean;
}

const round3 = (n: number) => Math.round(n * 1000) / 1000;

/** Fold the lots held for the row's OWN projects into its shelves.
 *
 *  A held lot is out of `available_qty` on the server, so it is missing from every
 *  figure on this row — but a line of the project it is held for may take it, and
 *  the split below gives it to exactly those lines first. Holds for a project with no
 *  line in this row stay out: nobody here may draw them. */
function withHeld(item: BatchDemandItem): BatchDemandItem {
  const asking = new Set(item.demand.map((l) => l.project_id).filter(Boolean));
  const usable = (item.project_holds ?? []).filter((h) => asking.has(h.project_id));
  if (!usable.length) return item;
  const warehouses = item.warehouses.map((w) => ({ ...w }));
  let extra = 0;
  for (const h of usable) {
    let point = warehouses.find((w) => w.warehouse_id === h.warehouse_id);
    if (!point) {
      point = { warehouse_id: h.warehouse_id, warehouse_name: h.warehouse_name, available_qty: 0 };
      warehouses.push(point);
    }
    point.available_qty = round3(point.available_qty + h.quantity);
    point.held_qty = round3((point.held_qty ?? 0) + h.quantity);
    extra += h.quantity;
  }
  return {
    ...item,
    warehouses,
    available_total: round3(item.available_total + extra),
    main_available_qty: item.main_available_qty === undefined
      ? undefined : round3(item.main_available_qty + extra),
    shortfall: round3(Math.max(0, item.total_demand - (item.available_total + extra))),
  };
}
const fmt = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(3).replace(/0+$/, ""));

/** Mirror of `split_demand` in backend/app/modules/indents/service.py.
 *
 *  Urgent-first is the right opening bid — it is what the rule says when nobody has
 *  looked — but the allocator is the one who knows that an urgent request for 90
 *  should not swallow the whole shelf while ten other points get nothing.
 *
 *  `fixed` holds the lines already typed over. They are honoured exactly and the
 *  remainder is shared among the rest, so editing one row never silently rewrites a
 *  row that was already settled. */
function splitPreview(
  lines: BatchDemandLine[],
  giving: number,
  fixed: Map<number, number> = new Map(),
  decimals = 3,
): Map<number, number> {
  const out = new Map<number, number>(lines.map((l) => [l.indent_item_id, 0]));
  const open = lines.filter((l) => !fixed.has(l.indent_item_id));
  // The unit's step. Pro-rata used to round every share to 3 dp whatever the unit was,
  // so 20 gloves across lines asking 10 and 7 proposed 5.7 gloves — a quantity nobody
  // can pick off a shelf. `decimals` is 0 for anything counted in whole numbers.
  const step = (value: number) => Math.floor(value * 10 ** decimals) / 10 ** decimals;

  let left = Math.max(0, giving);
  for (const [lineId, qty] of fixed) {
    out.set(lineId, qty);
    left -= qty;
  }
  left = step(Math.max(0, left));

  // A project's held lots go to that project's own lines before anything else: they
  // are the only lines allowed them, and spending free stock there instead would
  // leave the hold untouched and the other projects short.
  const heldLeft = new Map<number, number>();
  for (const line of open) {
    if (line.project_id && (line.project_held_qty ?? 0) > 0 && !heldLeft.has(line.project_id)) {
      heldLeft.set(line.project_id, line.project_held_qty ?? 0);
    }
  }
  const owed = (l: BatchDemandLine) => round3(l.pending_qty - (out.get(l.indent_item_id) ?? 0));
  for (const line of open) {
    const pool = line.project_id ? heldLeft.get(line.project_id) ?? 0 : 0;
    if (pool <= 0) continue;
    const take = step(Math.min(line.pending_qty, pool, left));
    if (take <= 0) continue;
    out.set(line.indent_item_id, take);
    heldLeft.set(line.project_id!, round3(pool - take));
    left = round3(left - take);
  }

  for (const line of open.filter((l) => l.priority === "URGENT")) {
    const take = Math.min(step(owed(line)), left);
    out.set(line.indent_item_id, round3((out.get(line.indent_item_id) ?? 0) + take));
    left = round3(left - take);
  }

  const rest = open.filter((l) => l.priority !== "URGENT" && owed(l) > 0);
  const wanted = rest.reduce((sum, l) => sum + owed(l), 0);
  if (left > 0 && wanted > 0) {
    // Largest remainder in whole steps of the unit, capped at what each line still
    // needs — the same rule `share_out` applies on the backend, so the proposal shown
    // here is exactly what gets reserved.
    const shares = splitQuantity(
      left, rest.map(owed), rest.map(owed), decimals,
    );
    rest.forEach((line, index) => out.set(
      line.indent_item_id, round3((out.get(line.indent_item_id) ?? 0) + shares[index])));
  }
  return out;
}

/** What the warehouse tier can actually serve.
 *
 *  Falls back to `available_total` when the API did not send `main_available_qty`, so
 *  an older backend behaves exactly as it did rather than reporting nothing available.
 */
const warehouseAvailable = (item: BatchDemandItem) =>
  item.main_available_qty ?? item.available_total;

const defaultPlan = (item: BatchDemandItem): ItemPlan => {
  // Only a WAREHOUSE-tier point is ever pre-selected. Where the only stock sits on the
  // chain the row opens with no shelf picked, which is the honest starting position:
  // taking it out of a LIP is a decision somebody has to make, not a default.
  const first = item.warehouses.find((w) => !isChainPoint(w) && w.available_qty > 0);
  return {
    splits: [{
      wh: first ? String(first.warehouse_id) : "",
      qty: String(Math.min(first?.available_qty ?? 0, item.total_demand)),
    }],
    edited: {},
    // Nothing the WAREHOUSE can serve: there is no allocation for it to make, so the
    // only outcome this row can have is a material request. Read off the warehouse
    // tier, not off `available_total` — stock parked at a LIP is not cover, and
    // counting it left the checkbox off and the shortfall short.
    procure: warehouseAvailable(item) <= 0 && item.total_demand > 0,
  };
};

/** The item as a shelf line for the shared brand rules (`allocationBrand.ts`). */
const shelfOf = (item: BatchDemandItem): ShelfLine => ({
  item_id: item.item_id, warehouses: item.warehouses,
});

/** What the cycle asked for, grouped by brand: "Logitech 14 · Any brand 6". */
export function askedGroups(item: BatchDemandItem) {
  const groups = new Map<string, { asked?: CombinationValue; qty: number; lines: number }>();
  for (const line of item.demand) {
    const asked = askedFor(line);
    const key = asked ? combinationKey(asked) : "any";
    const group = groups.get(key) ?? { asked, qty: 0, lines: 0 };
    group.qty = round3(group.qty + line.pending_qty);
    group.lines += 1;
    groups.set(key, group);
  }
  return [...groups.values()].sort((a, b) => b.qty - a.qty);
}

/** A row's free stock: of its brand when it names one, else the whole point. */
export const rowFree = (item: BatchDemandItem, split: Split) => {
  if (picked(split.combo)) return freeOf(shelfOf(item), split.wh, split.combo);
  return item.warehouses.find((w) => String(w.warehouse_id) === split.wh)?.available_qty ?? 0;
};

/** Brands asked for that this point holds none of — the row the save would refuse
 *  unless the desk picks what to give instead. */
export const askedMissingAt = (item: BatchDemandItem, wh: string) =>
  askedGroups(item).filter((g) => g.asked && freeOf(shelfOf(item), wh, g.asked) <= 0);

/** Does this row give some line another brand than it asked for? */
export const rowChangesBrand = (item: BatchDemandItem, split: Split) =>
  picked(split.combo) && item.demand.some((line) => isSubstitute(line, split.combo));

const sameRow = (a: Split, b: Split) =>
  a.wh === b.wh && combinationKey(a.combo) === combinationKey(b.combo);

const planTotal = (plan: ItemPlan) =>
  plan.splits.reduce((sum, s) => sum + (Number(s.qty) || 0), 0);

const fixedShares = (item: BatchDemandItem, plan: ItemPlan) => {
  const map = new Map<number, number>();
  for (const line of item.demand) {
    const typed = plan.edited[line.indent_item_id];
    if (typed === undefined) continue;
    // A line can never be given more than it asked for, whatever is typed.
    map.set(line.indent_item_id,
            Math.min(Math.max(0, Number(typed) || 0), line.pending_qty));
  }
  return map;
};

/**
 * Turn one item's plan into the decisions the allocation endpoint takes.
 *
 * Each indent's share is drawn from the chosen shelves in order until it is met, so a
 * line served partly from the main store and partly from an MDP becomes two decisions
 * on the same indent line — which is exactly what the single-indent screen produces
 * when it splits, and what `AllocationDecisionIn` has always accepted.
 */
function buildDecisions(
  item: BatchDemandItem, plan: ItemPlan, shares: Map<number, number>,
): AllocationDecision[] {
  // Each chosen point carries three budgets: what was typed for it (`left`), what of
  // that is genuinely free to anybody (`free`), and what is held per project
  // (`held`). A held lot may go only to its own project's lines, and the server
  // refuses anything else — so a line takes its project's held stock first, at
  // whichever point holds it, and only then free stock. Drawing points in the order
  // typed let a project's line spend free stock at the first point while its own
  // held lot sat at the second, and the other lines then reached for the hold.
  const holdsAt = (wh: number) => {
    const map = new Map<number, number>();
    for (const h of item.project_holds ?? []) {
      if (h.warehouse_id === wh) map.set(h.project_id, (map.get(h.project_id) ?? 0) + h.quantity);
    }
    return map;
  };
  const pools = plan.splits
    .map((s, index) => {
      const wh = Number(s.wh) || 0;
      const shelf = item.warehouses.find((w) => w.warehouse_id === wh);
      return {
        index,
        wh,
        left: Number(s.qty) || 0,
        // A row naming a brand draws that brand's free stock; holds are not per brand,
        // so a branded row never spends a project's held lot.
        free: picked(s.combo) ? rowFree(item, s)
          : shelf ? round3(shelf.available_qty - (shelf.held_qty ?? 0)) : 0,
        held: picked(s.combo) ? new Map<number, number>() : holdsAt(wh),
      };
    })
    .filter((p) => p.wh > 0 && p.left > 0);

  // {line: {source row: quantity}}, filled in two passes so held stock is spoken for
  // before any free stock is handed out. Keyed by the SOURCE ROW, not the point: two
  // rows on one point giving two brands are two decisions.
  const taken = new Map<number, Map<number, number>>();
  const need = new Map<number, number>(
    item.demand.map((l) => [l.indent_item_id, shares.get(l.indent_item_id) ?? 0]));
  const give = (lineId: number, source: number, qty: number) => {
    const row = taken.get(lineId) ?? new Map<number, number>();
    row.set(source, round3((row.get(source) ?? 0) + qty));
    taken.set(lineId, row);
    need.set(lineId, round3((need.get(lineId) ?? 0) - qty));
  };

  for (const line of item.demand) {
    if (!line.project_id) continue;
    for (const pool of pools) {
      const want = need.get(line.indent_item_id) ?? 0;
      const held = pool.held.get(line.project_id) ?? 0;
      const take = round3(Math.min(want, held, pool.left));
      if (take <= 0) continue;
      give(line.indent_item_id, pool.index, take);
      pool.held.set(line.project_id, round3(held - take));
      pool.left = round3(pool.left - take);
    }
  }
  for (const line of item.demand) {
    for (const pool of pools) {
      const want = need.get(line.indent_item_id) ?? 0;
      const take = round3(Math.min(want, pool.free, pool.left));
      if (take <= 0) continue;
      give(line.indent_item_id, pool.index, take);
      pool.free = round3(pool.free - take);
      pool.left = round3(pool.left - take);
    }
  }

  const out: AllocationDecision[] = [];
  for (const line of item.demand) {
    // The line's requested quantity belongs to the LINE, not to each split. Repeating
    // it on every row made the backend read one line asking 10 and served 6+4 as two
    // lines each 4 and 6 short — a material request for goods that were handed over.
    // Same rule the single-indent screen applies: first row only.
    let first = true;
    const push = (quantity: number, warehouse: number | null, split?: Split) => {
      // The brand this row gives (2026-12-13). Unset: nothing is sent and the server
      // keeps the brand the indent named — exactly what this screen always did.
      const combo = split?.combo;
      const brand = picked(combo) ? {
        brand_id: combo?.brand_id || null, variant_id: combo?.variant_id || null,
        model_id: combo?.model_id || null, no_brand: !combo?.brand_id && !!combo?.no_brand,
        substitution_reason: isSubstitute(line, combo) ? (split?.reason?.trim() || null) : null,
      } : {};
      out.push({
        indent_item_id: line.indent_item_id,
        item_id: item.item_id,
        item_code: item.item_code ?? undefined,
        item_name: item.item_name ?? undefined,
        uom_code: item.uom_code ?? undefined,
        requested_qty: first ? line.pending_qty : 0,
        quantity,
        warehouse_id: warehouse,
        // The server sets the indent's own project; 0 here is never trusted.
        project_id: 0,
        ...brand,
      });
      first = false;
    };
    const rows = [...(taken.get(line.indent_item_id) ?? new Map()).entries()]
      .filter(([, qty]) => qty > 0);
    if (!rows.length) {
      // "Give nothing" is a decision, and the ONLY way this line reaches procurement:
      // the backend works the shortfall out of `requested_qty - quantity` and raises
      // one material request for the indent. Skipped, the line was dropped from the
      // payload, its indent was never submitted at all, and a whole cycle's
      // out-of-stock demand went nowhere. Withheld on purpose (stock is there, the
      // allocator chose not to give it) stays skipped: the backend also refuses to buy
      // what is sitting on the shelf, but not sending it keeps the allocation honest.
      if (plan.procure) push(0, null);
      continue;
    }
    for (const [source, qty] of rows) {
      const split = plan.splits[source];
      push(qty, Number(split.wh) || null, split);
    }
  }
  return out;
}

/**
 * Under a shelf row: what the person needs to know about its brand, in a sentence.
 *
 * - The row gives the brand each indent asked for, and this point holds none of one of
 *   them: say so, and offer the brands that ARE here as one-tap choices — the save
 *   would otherwise refuse it with "only 0 is free".
 * - The row gives another brand than some indents asked for: ask why (recorded on each
 *   changed line, and shown to the approver).
 */
function BrandRowNotes({ item, split, onPick, onReason }: {
  item: BatchDemandItem;
  split: Split;
  onPick: (combo: CombinationValue) => void;
  onReason: (reason: string) => void;
}) {
  // No brand section at all without the right (2026-12-14) — note included.
  const mayPickBrand = useMayPickBrand("allocation.change_brand");
  if (!mayPickBrand || !split.wh) return null;
  if (!picked(split.combo)) {
    const missing = askedMissingAt(item, split.wh);
    const here = combosAt(shelfOf(item), split.wh);
    if (!missing.length || !here.length) return null;
    return (
      <div role="note" className="basis-full rounded-xl border border-warn/30 bg-warn-bg/60 px-3 py-2 text-sm">
        <div className="flex items-start gap-2 text-ink">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden />
          <span>
            No <strong>{missing.map((g) => combinationLabel(g.asked)).join(" or ")}</strong> free
            at this point for {missing.reduce((n, g) => n + g.lines, 0)} of these indents.
            {" Give another brand that is here:"}
          </span>
        </div>
        <div className="mt-2 flex flex-wrap gap-2 pl-6">
          {here.map((option) => (
            <button
              key={option.id}
              type="button"
              onClick={() => onPick({ ...option, combination_any: false })}
              className="inline-flex min-h-9 items-center gap-1.5 rounded-full border border-line bg-content1 px-3 text-xs font-semibold text-ink-700 transition hover:border-brand/60 hover:text-brand"
            >
              {combinationLabel(option)}
              <span className="font-normal text-muted">
                {fmt(option.stock_qty ?? 0)} {item.uom_code ?? ""}
              </span>
            </button>
          ))}
        </div>
      </div>
    );
  }
  if (!rowChangesBrand(item, split)) return null;
  const changed = item.demand.filter((line) => isSubstitute(line, split.combo));
  return (
    <div className="flex basis-full flex-wrap items-center gap-2 rounded-xl border border-brand/20 bg-brand-050/50 px-3 py-2 text-sm">
      <span className="text-ink">
        Giving <strong>{combinationLabel(split.combo)}</strong> to {changed.length}
        {changed.length === 1 ? " indent" : " indents"} that asked for another brand —
        recorded as a brand change.
      </span>
      <input
        value={split.reason ?? ""}
        onChange={(e) => onReason(e.target.value)}
        maxLength={300}
        placeholder="Why? e.g. asked brand out of stock, same spec"
        aria-label="Reason for the brand change"
        className="h-9 min-w-[14rem] flex-1 rounded-lg border border-line bg-content1 px-3 text-sm outline-none focus:border-brand"
      />
    </div>
  );
}

/** A line's own brand cell: what it asked for, and what it is getting if different. */
function LineBrand({ line, plan }: { line: BatchDemandLine; plan: ItemPlan }) {
  const asked = askedFor(line);
  const given = plan.splits.find((s) => picked(s.combo) && Number(s.qty) > 0)?.combo;
  const changing = given && plan.splits.every((s) => !s.wh || picked(s.combo))
    && isSubstitute(line, given);
  return (
    <div className="flex flex-col items-start gap-1">
      {asked ? <CombinationTag value={asked} /> : <CombinationTag value={{ combination_any: true }} />}
      {changing && (
        <span className="text-[11px] font-semibold text-brand">→ {combinationLabel(given)}</span>
      )}
    </div>
  );
}

function ItemRow({ item, plan, onChange }: {
  item: BatchDemandItem;
  plan: ItemPlan;
  onChange: (next: ItemPlan) => void;
}) {
  // No brand section without "allocation.change_brand" (2026-12-14) — see useMayPickBrand.
  const mayPickBrand = useMayPickBrand("allocation.change_brand");
  const [open, setOpen] = useState(false);

  const giving = planTotal(plan);
  const shares = useMemo(
    () => splitPreview(item.demand, giving, fixedShares(item, plan), item.uom_decimals),
    [item, plan, giving],
  );
  const handed = item.demand.reduce(
    (sum, line) => sum + (shares.get(line.indent_item_id) ?? 0), 0);
  const short = round3(item.total_demand - handed);
  // Two very different reasons a line goes unserved, and they must not be confused —
  // the same distinction BUG_SCM_016 forced onto the single-indent screen. Only demand
  // the shelf genuinely cannot cover becomes a material request. Quantity the
  // allocator deliberately withheld is still sitting in stock and must NOT be bought
  // again.
  //
  // FIXED 2026-08-22 — "still in stock" means the WAREHOUSE still holds it. Measured
  // against `available_total`, 5 units parked at a LIP made a demand of 44 read as
  // "39 to procurement · 5 not issued, still in stock", and those 5 were never bought
  // and never issued. Only what is left on the warehouse tier AFTER what this plan is
  // already drawing off it can be called withheld; a chain point the allocator chose
  // to draw from is counted in `handed` and so needs no term of its own.
  const takenFromWarehouse = plan.splits.reduce((sum, split) => {
    const point = item.warehouses.find((w) => String(w.warehouse_id) === split.wh);
    return point && !isChainPoint(point) ? sum + (Number(split.qty) || 0) : sum;
  }, 0);
  // FIXED 2026-08-22 (P1) — warehouse stock only counts as cover when this plan
  // actually DRAWS from the warehouse tier. A point picked with qty 0 means "not
  // serving from shelves", and the old math (`WA - taken`) cancelled the typed
  // quantity out of `short - coverable`, so the procurement count sat frozen no
  // matter what the top field said — it only moved from the per-indent Gets box,
  // which never touches `takenFromWarehouse`.
  const drawsWarehouse = plan.splits.some((s) => {
    const point = item.warehouses.find((w) => String(w.warehouse_id) === s.wh);
    return !!point && !isChainPoint(point) && (Number(s.qty) || 0) > 0;
  });
  const coverable = drawsWarehouse
    ? Math.max(0, warehouseAvailable(item) - takenFromWarehouse)
    : 0;
  const unavailable = round3(Math.max(0, short - coverable));
  // Ticked means BUY THE SHORTFALL — every unit this split did not serve, not just
  // the slice no shelf could ever have covered. The number on the checkbox is what
  // the allocator is committing to purchase, so it answers to the tick, and it now
  // answers to the source rows above it too.
  const toProcure = round3(plan.procure ? Math.max(0, short) : unavailable);
  const withheld = round3(short - unavailable);
  // Hand-edits can add up to more than the shelves offer, or leave some unspoken for.
  // Both are said out loud rather than silently corrected — the allocator is the one
  // deciding, and a number that moves on its own is worse than one that is flagged.
  const overGiven = round3(handed - giving);

  /** What the OTHER hand-set lines have already claimed of the total being taken off
   *  the shelves — the ceiling for the line currently being typed into. */
  const otherFixed = (lineId: number) =>
    [...fixedShares(item, plan)].reduce(
      (sum, [id, qty]) => (id === lineId ? sum : sum + qty), 0);

  /** The most this source row may take: what its shelf still has free after the other
   *  rows claimed theirs, and never more than the item is actually short.
   *
   *  Clamped on the way in rather than warned about afterwards. `max` on a number
   *  input does not stop typing — 166 could be entered against a demand of 15 and the
   *  surplus silently vanished, because the split can never hand out more than each
   *  line asked for. A box that cannot hold a wrong number beats a message saying it
   *  did. */
  const clampSplit = (index: number, row: Split, typed: string) => {
    const raw = Math.max(0, Number(typed) || 0);
    const otherRows = plan.splits.reduce(
      (sum, s, j) => (j === index ? sum : sum + (Number(s.qty) || 0)), 0);
    return String(round3(Math.max(0, Math.min(
      raw, freeOn(row, index), item.total_demand - otherRows))));
  };

  const setSplit = (i: number, patch: Partial<Split>) =>
    onChange({ ...plan, splits: plan.splits.map((s, j) => (j === i ? { ...s, ...patch } : s)) });
  /** Point or brand changed: the typed quantity is re-clamped to what the new choice
   *  holds, so switching to a brand with 4 free cannot leave 20 in the box. */
  const repoint = (i: number, patch: Partial<Split>) => {
    const row = { ...plan.splits[i], ...patch };
    setSplit(i, { ...patch, qty: clampSplit(i, row, row.qty || String(item.total_demand)) });
  };
  const addSplit = () =>
    onChange({ ...plan, splits: [...plan.splits, { wh: "", qty: "" }] });
  const removeSplit = (i: number) =>
    onChange({ ...plan, splits: plan.splits.filter((_, j) => j !== i) });

  /** What this row's point — of this row's brand, when it names one — can still offer,
   *  given what the other rows already claimed of the same thing. */
  function freeOn(row: Split, index: number) {
    if (!row.wh) return 0;
    const claimed = plan.splits.reduce(
      (sum, s, j) => (j !== index && sameRow(s, row) ? sum + (Number(s.qty) || 0) : sum), 0);
    return round3(Math.max(0, rowFree(item, row) - claimed));
  }
  const overShelf = plan.splits.some(
    (s, i) => s.wh && (Number(s.qty) || 0) > freeOn(s, i));
  const asked = askedGroups(item);

  return (
    <Card className="p-0">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-3 px-4 py-3 text-left min-h-[44px]"
      >
        {open ? <ChevronDown className="h-4 w-4 shrink-0 text-muted" />
              : <ChevronRight className="h-4 w-4 shrink-0 text-muted" />}
        <div className="min-w-0 flex-1">
          <div className="truncate font-semibold text-ink">{item.item_name ?? "—"}</div>
          <div className="truncate font-mono text-xs text-muted">{item.item_code ?? "—"}</div>
          {/* What the cycle asked for, by brand (2026-12-13) — the first thing to
              know before choosing what to give. */}
          {asked.some((g) => g.asked) && (
            <div className="mt-1 flex flex-wrap items-center gap-1.5" aria-label="Brands asked for">
              <span className="text-[11px] font-medium text-muted">Asked:</span>
              {asked.map((g) => (
                <span key={combinationKey(g.asked)} className="inline-flex items-center gap-1">
                  {g.asked
                    ? <CombinationTag value={g.asked} />
                    : <CombinationTag value={{ combination_any: true }} />}
                  <span className="text-[11px] font-semibold text-ink-700">{fmt(g.qty)}</span>
                </span>
              ))}
            </div>
          )}
        </div>
        <div className="hidden shrink-0 text-right sm:block">
          <div className="text-[11px] uppercase tracking-wide text-muted">Wanted</div>
          <div className="font-semibold text-ink">
            {fmt(item.total_demand)} {item.uom_code ?? ""}
          </div>
        </div>
        <div className="hidden shrink-0 text-right sm:block">
          <div className="text-[11px] uppercase tracking-wide text-muted">Giving</div>
          <div className="font-semibold text-brand">{fmt(handed)}</div>
        </div>
        <div className="shrink-0 text-right">
          <div className="text-[11px] uppercase tracking-wide text-muted">Indents</div>
          <div className="font-semibold text-ink">{item.indent_count}</div>
        </div>
        {item.shortfall > 0 && (
          <Chip size="sm" color="warning" variant="flat" className="shrink-0">
            <AlertTriangle className="mr-1 inline h-3 w-3" />
            {fmt(item.shortfall)} short
          </Chip>
        )}
        {item.urgent_count > 0 && (
          <Chip size="sm" color="danger" variant="flat" className="shrink-0">
            {item.urgent_count} urgent
          </Chip>
        )}
      </button>

      {open && (
        <div className="border-t border-line px-4 py-3">
          {/* Source shelves. Same shape as the single-indent screen's splits, because
              it is the same decision: no one store holds a month of demand. */}
          <div className="mb-3 space-y-2">
            {plan.splits.map((split, i) => (
              <div key={i} className="flex flex-wrap items-end gap-2">
                <div className="w-72">
                  {i === 0 && (
                    <label className="mb-1 block text-[11px] font-semibold uppercase tracking-wide text-muted">
                      From which shelf
                    </label>
                  )}
                  <select
                    value={split.wh}
                    // Moving to a smaller point re-clamps what is already typed, so
                    // switching from a store holding 977 to one holding 1 cannot leave
                    // 977 sitting in the box.
                    // A new point keeps the brand only if that point holds it.
                    onChange={(e) => repoint(i, {
                      wh: e.target.value,
                      combo: split.combo && freeOf(shelfOf(item), e.target.value, split.combo) > 0
                        ? split.combo : undefined,
                    })}
                    aria-label={`Source warehouse ${i + 1} for ${item.item_name ?? "item"}`}
                    className="h-11 w-full rounded-lg border border-line bg-content1 px-2 text-sm text-ink"
                  >
                    <option value="">— pick a point —</option>
                    {/* Warehouses first, then the distribution points, and a chain
                        point says so on its own row: drawing stock back out of a LIP
                        is allowed and is sometimes right, but the picker must never
                        let it happen by accident. */}
                    {orderPoints(item.warehouses).map((w) => (
                      <option key={w.warehouse_id} value={String(w.warehouse_id)}>
                        {w.warehouse_name} ({fmt(w.available_qty)} free
                        {w.held_qty ? `, incl. ${fmt(w.held_qty)} held for these projects` : ""})
                        {isChainPoint(w) ? " · distribution point" : ""}
                      </option>
                    ))}
                  </select>
                </div>
                {/* The brand this row gives (2026-12-13) — the same picker, the same
                    in-stock list and the same rules as the single-indent screen. */}
                {mayPickBrand && split.wh && combosAt(shelfOf(item), split.wh).length > 0 && (
                  <div className="w-64">
                    {i === 0 && (
                      <label className="mb-1 block text-[11px] font-semibold uppercase tracking-wide text-muted">
                        Brand to give
                      </label>
                    )}
                    <CombinationPicker
                      permission="allocation.change_brand"
                      options={combosAt(shelfOf(item), split.wh)}
                      value={split.combo ?? { combination_any: true }}
                      allowAny
                      anyLabel="As each indent asked"
                      uom={item.uom_code}
                      ariaLabel={`Brand to give from source ${i + 1} for ${item.item_name ?? "item"}`}
                      onChange={(next) => repoint(i, {
                        combo: next.combination_any ? undefined : next,
                        reason: next.combination_any ? undefined : split.reason,
                      })}
                    />
                  </div>
                )}
                <div className="w-36">
                  {i === 0 && (
                    <label className="mb-1 block text-[11px] font-semibold uppercase tracking-wide text-muted">
                      Take from here
                    </label>
                  )}
                  <Input
                    type="number"
                    min={0}
                    max={freeOn(split, i)}
                    data-decimals={item.uom_decimals ?? undefined}
                    value={split.qty}
                    onChange={(e) => setSplit(i, { qty: clampSplit(i, split, e.target.value) })}
                    aria-label={`Quantity from source ${i + 1} for ${item.item_name ?? "item"}`}
                  />
                </div>
                {plan.splits.length > 1 && (
                  <Button variant="ghost" aria-label={`Remove source ${i + 1}`}
                          onClick={() => removeSplit(i)}>
                    <Trash2 size={14} />
                  </Button>
                )}
                <BrandRowNotes
                  item={item}
                  split={split}
                  onPick={(combo) => repoint(i, { combo })}
                  onReason={(reason) => setSplit(i, { reason })}
                />
              </div>
            ))}
            <Button variant="subtle" onClick={addSplit}>
              <Plus size={14} /> Take some from another point
            </Button>
          </div>

          <p className="mb-3 text-sm text-muted">
            Giving <strong className="text-ink">{fmt(handed)} {item.uom_code ?? ""}</strong>
            {" "}of {fmt(item.total_demand)} asked.
            {unavailable > 0 && (
              <span className={plan.procure ? "text-warning" : "text-muted"}>
                {" "}· {fmt(plan.procure ? toProcure : unavailable)} {item.uom_code ?? ""}
                {plan.procure
                  ? " goes to procurement"
                  : " cannot be served from any shelf — tick below to buy it in"}
              </span>
            )}
            {withheld > 0 && (
              <span className="text-muted">
                {" "}· {fmt(withheld)} {item.uom_code ?? ""} not issued — still in
                stock, so nothing is sent to procurement
              </span>
            )}
            {overShelf && (
              <span className="text-danger"> · more than a point actually holds</span>
            )}
            {overGiven > 0 && (
              <span className="text-danger">
                {" "}· hand-set shares exceed what you are taking off the shelves by {fmt(overGiven)}
              </span>
            )}
            <br />
            The split below is a starting proposal — urgent first, then the rest share
            what is left. <strong className="text-ink">Change any line</strong> and the
            remainder re-splits around it.
            {Object.keys(plan.edited).length > 0 && (
              <button
                type="button"
                className="ml-2 text-xs font-medium text-brand underline"
                onClick={() => onChange({ ...plan, edited: {} })}
              >
                Reset the split
              </button>
            )}
          </p>

          {/* The one thing this screen could not say. A line given nothing is only
              sent as a zero decision when this is ticked, and that zero is what the
              backend turns into a material request — exactly what the single-indent
              screen has always posted. Ticked by default when no shelf holds any of
              it, because then there is no other answer to give. */}
          {toProcure > 0 && (
            <label className="mb-3 flex min-h-11 items-center gap-2 text-sm text-ink">
              <input
                type="checkbox"
                checked={plan.procure}
                onChange={(e) => onChange({ ...plan, procure: e.target.checked })}
                className="h-4 w-4"
                aria-label={`Send the shortfall of ${item.item_name ?? "this item"} to procurement`}
              />
              <span>
                Send the {fmt(toProcure)} {item.uom_code ?? ""} no shelf can cover to
                procurement
                <span className="ml-1 text-muted">
                  — raises a material request on each indent's own approval ladder
                </span>
              </span>
            </label>
          )}

          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
                  <th className="px-2 py-2 font-medium">Indent</th>
                  <th className="px-2 py-2 font-medium">Raised by</th>
                  <th className="px-2 py-2 font-medium">Point</th>
                  <th className="px-2 py-2 font-medium">Asked for</th>
                  <th className="px-2 py-2 text-right font-medium">Wants</th>
                  <th className="px-2 py-2 text-right font-medium">Gets</th>
                </tr>
              </thead>
              <tbody>
                {item.demand.map((line) => {
                  const gets = shares.get(line.indent_item_id) ?? 0;
                  const touched = plan.edited[line.indent_item_id] !== undefined;
                  return (
                    <tr key={line.indent_item_id} className="border-b border-line/60">
                      <td className="px-2 py-2 font-mono text-xs">
                        {line.indent_no}
                        {line.priority === "URGENT" && (
                          <Chip size="sm" color="danger" variant="flat" className="ml-2">
                            Urgent
                          </Chip>
                        )}
                      </td>
                      <td className="px-2 py-2">{line.requested_by_name ?? "—"}</td>
                      <td className="px-2 py-2 text-muted">
                        {line.office_name ?? line.project_name ?? "—"}
                        {(line.project_held_qty ?? 0) > 0 && (
                          <div className="text-[11px] text-secondary">
                            {fmt(line.project_held_qty ?? 0)} held for {line.project_name ?? "this project"}
                          </div>
                        )}
                      </td>
                      <td className="px-2 py-2">
                        <LineBrand line={line} plan={plan} />
                      </td>
                      <td className="px-2 py-2 text-right">{fmt(line.pending_qty)}</td>
                      <td className="px-2 py-2 text-right">
                        <div className="flex items-center justify-end gap-2">
                          <QuantityInput
                            decimals={item.uom_decimals ?? 3}
                            min={0}
                            max={line.pending_qty}
                            data-decimals={item.uom_decimals ?? undefined}
                            value={plan.edited[line.indent_item_id] ?? fmt(gets)}
                            // Clamped to what this line asked for and to what is
                            // actually being taken off the shelves, so a hand-set
                            // share can never promise stock the sources do not cover.
                            onChange={(raw) => onChange({
                              ...plan,
                              edited: {
                                ...plan.edited,
                                [line.indent_item_id]: /\.$|^$/.test(raw) ? raw : String(round3(Math.max(0, Math.min(
                                  Number(raw) || 0,
                                  line.pending_qty,
                                  round3(giving - otherFixed(line.indent_item_id)),
                                )))),
                              },
                            })}
                            aria-label={`Quantity for ${line.indent_no}`}
                            className={`h-9 w-24 rounded-lg border border-line bg-content1 px-2 text-right text-sm font-semibold
                              ${gets >= line.pending_qty ? "text-ok" : gets > 0 ? "text-warning" : "text-muted"}`}
                          />
                          {touched && (
                            <button
                              type="button"
                              aria-label={`Undo edit for ${line.indent_no}`}
                              className="text-xs text-muted underline"
                              onClick={() => {
                                const next = { ...plan.edited };
                                delete next[line.indent_item_id];
                                onChange({ ...plan, edited: next });
                              }}
                            >
                              undo
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Card>
  );
}

export function BatchDemandView({ cycle }: { cycle?: string }) {
  const qc = useQueryClient();
  const [plans, setPlans] = useState<Record<number, ItemPlan>>({});
  const [result, setResult] = useState<
    { created: number; failed: { indent_no?: string | null; reason: string }[] } | null
  >(null);

  const batch = useQuery({
    queryKey: ["batch-demand", cycle ?? "all"],
    queryFn: () => getBatchDemand(cycle),
  });
  const items = useMemo(() => (batch.data?.items ?? []).map(withHeld), [batch.data]);

  const planFor = (item: BatchDemandItem) => plans[item.item_id] ?? defaultPlan(item);

  /** Every item's decisions, regrouped into one allocation per INDENT — which is the
   *  document the backend actually writes. */
  const allocations = useMemo(() => {
    const byIndent = new Map<number, AllocationDecision[]>();
    const indentOf = new Map<number, number>();
    for (const item of items) {
      const plan = planFor(item);
      const shares = splitPreview(
        item.demand, planTotal(plan), fixedShares(item, plan), item.uom_decimals);
      for (const line of item.demand) indentOf.set(line.indent_item_id, line.indent_id);
      for (const decision of buildDecisions(item, plan, shares)) {
        const indentId = indentOf.get(decision.indent_item_id)!;
        byIndent.set(indentId, [...(byIndent.get(indentId) ?? []), decision]);
      }
    }
    return [...byIndent].map(([indent_id, decisions]) => ({ indent_id, decisions }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items, plans]);

  const indentNoOf = useMemo(() => new Map(
    items.flatMap((item) => item.demand.map((line) => [line.indent_id, line.indent_no] as const)),
  ), [items]);

  // SCM_0146: a cycle is sent in chunks. One request for the whole month ran into
  // the 200-document request limit (and the gateway timeout) on a large cycle, and the
  // storekeeper saw one red error for 900 good decisions. Each chunk is independent —
  // the backend is per-indent anyway — and the results are added up.
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const submit = useMutation({
    mutationFn: async () => {
      const merged = { created_count: 0, created_indent_ids: [] as number[],
                       failed: [] as { indent_id: number; indent_no?: string | null; reason: string }[] };
      setProgress({ done: 0, total: allocations.length });
      for (let start = 0; start < allocations.length; start += BATCH_CHUNK) {
        const chunk = allocations.slice(start, start + BATCH_CHUNK);
        try {
          const part = await createAllocationsBatch(chunk);
          merged.created_count += part.created_count;
          merged.created_indent_ids.push(...part.created_indent_ids);
          merged.failed.push(...part.failed);
        } catch (error) {
          // A chunk the server refused outright: every indent in it is reported, by
          // name where the screen knows it, and the rest of the cycle still goes.
          const reason = errorMessage(error) || "The server did not accept this part of the cycle.";
          merged.failed.push(...chunk.map((row) => ({
            indent_id: row.indent_id, indent_no: indentNoOf.get(row.indent_id) ?? null, reason,
          })));
        }
        setProgress({ done: Math.min(start + chunk.length, allocations.length), total: allocations.length });
      }
      return merged;
    },
    onSettled: () => setProgress(null),
    onSuccess: (data) => {
      setResult({ created: data.created_count, failed: data.failed });
      setPlans({});
      // The served indents drop out of the batch, so it has to be re-read rather than
      // patched — and the queue behind it counts the same rows.
      qc.invalidateQueries({ queryKey: ["batch-demand"] });
      qc.invalidateQueries({ queryKey: ["fulfilment-batches"] });
      qc.invalidateQueries({ queryKey: ["fulfillment-queue"] });
    },
  });

  if (batch.error) {
    return (
      <p className="rounded-lg border border-danger/40 bg-danger/10 p-4 text-sm text-danger">
        {(batch.error as Error).message}
      </p>
    );
  }
  if (batch.isLoading) return <Card className="p-2"><LoadingRows rows={4} className="p-0" /></Card>;
  if (items.length === 0) {
    return (
      <Card className="p-6 text-sm text-muted">
        {result
          ? `${result.created} allocation${result.created === 1 ? "" : "s"} raised — nothing else outstanding.`
          : "Nothing outstanding. Items appear here the moment an approved line is owed more than has been allocated."}
      </Card>
    );
  }

  const indentCount = allocations.length;

  return (
    <div className="space-y-2">
      {result && (
        <Card className="p-4 text-sm">
          {result.created > 0
            ? <p className="font-semibold text-ok">
                {result.created} allocation{result.created === 1 ? "" : "s"} raised and sent
                for approval.
              </p>
            : <p className="font-semibold text-danger">Nothing was allocated.</p>}
          {result.failed.length > 0 && (
            <p className="mt-1 text-xs text-muted">
              {result.failed.length} indent{result.failed.length === 1 ? "" : "s"} could not be
              allocated — each one is listed with the reason. The others are not affected.
            </p>
          )}
          {result.failed.length > 0 && (
            <ul className="mt-2 space-y-1 text-danger">
              {result.failed.map((f, i) => (
                <li key={i}>{f.indent_no ?? "An indent"}: {f.reason}</li>
              ))}
            </ul>
          )}
        </Card>
      )}

      {items.map((item) => (
        <ItemRow
          key={item.item_id}
          item={item}
          plan={planFor(item)}
          onChange={(next) => setPlans((cur) => ({ ...cur, [item.item_id]: next }))}
        />
      ))}

      {/* One submit for the whole cycle. It still raises one allocation per indent —
          the storekeeper just stops clicking through 900 screens to say so. */}
      <Card className="sticky bottom-2 flex flex-wrap items-center justify-between gap-3 p-4">
        <p className="text-sm text-muted">
          {indentCount === 0
            ? "Nothing to allocate yet — set a quantity above."
            : `Raises ${indentCount} allocation${indentCount === 1 ? "" : "s"}, one per indent, each going for approval on its own ladder.`}
        </p>
        {/* Same permission as the single-indent Submit: it is the same decision,
            raised for a whole cycle at once. */}
        <Can do="allocation.submit">
          <Button
            disabled={indentCount === 0 || submit.isPending}
            onClick={() => { setResult(null); submit.mutate(); }}
          >
            <Send className="h-4 w-4" />
            {submit.isPending
              ? progress && progress.total > BATCH_CHUNK
                ? `Submitting… ${progress.done} of ${progress.total}`
                : "Submitting…"
              : `Submit all ${indentCount}`}
          </Button>
        </Can>
      </Card>

      {submit.error && (
        <p className="rounded-lg border border-danger/40 bg-danger/10 p-4 text-sm text-danger">
          {(submit.error as Error).message}
        </p>
      )}
    </div>
  );
}
