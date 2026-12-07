/**
 * Consumption's screen rules, pure. The server re-checks every one of them — a screen
 * that only hid a button would not be a rule — but a number the user can see is wrong
 * BEFORE the save is a sentence they do not have to decode afterwards.
 */
import type { EntryInput, EntryType, StockLine } from "./types";

export interface Picked { row: StockLine; qty: string }

/** One shelf row's identity: exactly what the server draws from, so two rows of one item
 *  in two batches (or two bins) are two lines and never one merged number. */
export function lineKey(r: Pick<StockLine, "item_id" | "bin_id" | "batch_id" | "brand_id" | "variant_id" | "model_id" | "warehouse_id">): string {
  return [r.warehouse_id, r.item_id, r.bin_id, r.batch_id, r.brand_id, r.variant_id, r.model_id].join("-");
}

export function toNumber(v: string | number | null | undefined): number {
  const n = typeof v === "number" ? v : parseFloat(String(v ?? ""));
  return Number.isFinite(n) ? n : 0;
}

/** More than the shelf holds. Compared to the third decimal, the precision the ledger keeps. */
export function overStock(p: Picked): boolean {
  return Math.round(toNumber(p.qty) * 1000) > Math.round(toNumber(p.row.available_qty) * 1000);
}

/** Rows with a quantity in them. A blank or zero box means "not taking this". */
export function takenRows(picked: Record<string, Picked>): Picked[] {
  return Object.values(picked).filter((p) => toNumber(p.qty) > 0);
}

export function totalQty(picked: Record<string, Picked>): number {
  return takenRows(picked).reduce((sum, p) => sum + toNumber(p.qty), 0);
}

/** Why the entry cannot be saved yet — a sentence, or null when it can. */
export function blocker(args: {
  picked: Record<string, Picked>; type: EntryType; reason: string; warehouseId: number | null;
  today: string; date: string;
}): string | null {
  if (!args.warehouseId) return "Choose the point you are recording against.";
  const rows = takenRows(args.picked);
  if (rows.length === 0) return "Enter a quantity against at least one item.";
  const over = rows.find(overStock);
  if (over) return `${over.row.item_name ?? "An item"}: more than the ${toNumber(over.row.available_qty)} you hold.`;
  if (args.type === "WASTAGE" && !args.reason) return "Say why it was wasted.";
  if (args.date > args.today) return "The date of use cannot be in the future.";
  return null;
}

export function toInput(args: {
  picked: Record<string, Picked>; type: EntryType; reason: string; warehouseId: number;
  date: string; remarks: string;
}): EntryInput {
  return {
    entry_type: args.type,
    warehouse_id: args.warehouseId,
    consumed_on: args.date,
    reason: args.type === "WASTAGE" ? args.reason : null,
    remarks: args.remarks.trim() || null,
    items: takenRows(args.picked).map(({ row, qty }) => ({
      item_id: row.item_id, quantity: toNumber(qty), bin_id: row.bin_id,
      batch_id: row.batch_id, brand_id: row.brand_id, variant_id: row.variant_id,
      model_id: row.model_id,
    })),
  };
}

/** A pill for each status, in the shared vocabulary of `StatusPill`. */
export const STATUS_PILL: Record<string, { status: string; label: string }> = {
  POSTED: { status: "APPROVED", label: "Recorded" },
  REVERSED: { status: "CANCELLED", label: "Reversed" },
};

export function todayISO(): string {
  const d = new Date();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${mm}-${dd}`;
}
