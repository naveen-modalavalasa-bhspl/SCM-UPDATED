import { describe, expect, it } from "vitest";
import {
  blocker, lineKey, overStock, takenRows, toInput, totalQty, type Picked,
} from "../rules";
import type { StockLine } from "../types";

const row = (over: Partial<StockLine> = {}): StockLine => ({
  item_id: 7, item_code: "GLV-1", item_name: "Gloves", uom_code: "PKT", warehouse_id: 3,
  warehouse_name: "LIP A", bin_id: 0, bin_code: null, batch_id: 5, batch_no: "B5",
  expiry_date: null, brand_id: 0, variant_id: 0, model_id: 0, brand_name: null,
  variant_name: null, model_name: null, available_qty: 10, recordable: true,
  blocked_reason: null, ...over,
});
const pick = (r: StockLine, qty: string): Record<string, Picked> => ({ [lineKey(r)]: { row: r, qty } });
const base = { type: "CONSUMPTION" as const, reason: "", warehouseId: 3, today: "2026-12-07", date: "2026-12-07" };

describe("consumption rules", () => {
  it("keys two batches of one item apart", () => {
    expect(lineKey(row({ batch_id: 5 }))).not.toBe(lineKey(row({ batch_id: 6 })));
    expect(lineKey(row({ bin_id: 1 }))).not.toBe(lineKey(row({ bin_id: 2 })));
  });

  it("treats a blank or zero box as not taking the row", () => {
    expect(takenRows({ ...pick(row(), ""), ...pick(row({ batch_id: 6 }), "0") })).toHaveLength(0);
  });

  it("flags more than the shelf holds, to the third decimal", () => {
    expect(overStock({ row: row({ available_qty: "2.500" }), qty: "2.5" })).toBe(false);
    expect(overStock({ row: row({ available_qty: "2.500" }), qty: "2.501" })).toBe(true);
  });

  it("blocks with a sentence, in the order a person would fix them", () => {
    expect(blocker({ ...base, picked: {}, warehouseId: null })).toMatch(/point/);
    expect(blocker({ ...base, picked: {} })).toMatch(/quantity/);
    expect(blocker({ ...base, picked: pick(row(), "11") })).toMatch(/more than the 10/);
    expect(blocker({ ...base, type: "WASTAGE", picked: pick(row(), "1") })).toMatch(/why/);
    expect(blocker({ ...base, picked: pick(row(), "1"), date: "2026-12-08" })).toMatch(/future/);
    expect(blocker({ ...base, picked: pick(row(), "1") })).toBeNull();
  });

  it("sends the shelf row it was shown, and a reason only for wastage", () => {
    const picked = pick(row({ bin_id: 2, batch_id: 9, brand_id: 4 }), "3");
    const wasted = toInput({ picked, type: "WASTAGE", reason: "EXPIRED", warehouseId: 3,
      date: "2026-12-07", remarks: " spoiled " });
    expect(wasted.reason).toBe("EXPIRED");
    expect(wasted.remarks).toBe("spoiled");
    expect(wasted.items[0]).toMatchObject({ item_id: 7, quantity: 3, bin_id: 2, batch_id: 9, brand_id: 4 });
    const used = toInput({ picked, type: "CONSUMPTION", reason: "EXPIRED", warehouseId: 3,
      date: "2026-12-07", remarks: "" });
    expect(used.reason).toBeNull();
    expect(totalQty(picked)).toBe(3);
  });
});
