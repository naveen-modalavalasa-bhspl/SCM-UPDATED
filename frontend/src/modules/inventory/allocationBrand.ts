/**
 * Which brand an allocation gives — ONE set of rules for both allocation screens
 * (2026-12-13).
 *
 * The single-indent screen (`AllocationPage`) could give another brand than the
 * indent asked for since 2026-10-24; the monthly cycle screen (`BatchDemandView`)
 * could not — it added every brand together, sent no brand, and the save then held
 * each line to the brand it asked for: 0 Logitech free, refused, while 30 Dell sat on
 * the shelf. Both screens now read these functions, so a rule changed here changes on
 * both, and neither keeps a second copy.
 *
 * A "shelf line" is anything that says what was asked (its brand / variant / model)
 * and where the stock is, per point and per combination — a proposal line on the
 * single-indent screen, or one brand's group of indents on the monthly one.
 */
import { combinationKey, inStockOptions, type Combination, type CombinationValue } from "@/shared/combination";
import { orderPoints } from "./warehouseTiers";

export interface ShelfPoint {
  warehouse_id: number;
  warehouse_name?: string | null;
  warehouse_type?: string | null;
  combinations?: (Combination & { available_qty: number })[];
}

export interface ShelfLine extends Combination {
  item_id: number;
  warehouses: ShelfPoint[];
}

/** A line whose indent named its combination. The desk may still give ANOTHER brand
 *  in stock — recorded on the allocation as a brand change. */
export const named = (line: Combination) => !!line.brand_id;

/** The combination the indent asked for, as a picker value. */
export const askedFor = (line: Combination): CombinationValue | undefined => named(line) ? {
  brand_id: line.brand_id, variant_id: line.variant_id || null, model_id: line.model_id || null,
  brand_name: line.brand_name ?? null, variant_name: line.variant_name ?? null,
  model_name: line.model_name ?? null, combination_any: false,
} : undefined;

/** Does this pick give another brand than the indent named? */
export const isSubstitute = (line: Combination, combo?: CombinationValue) =>
  named(line) && !!(combo?.brand_id || combo?.no_brand)
  && combinationKey(combo) !== combinationKey(askedFor(line));

/** A pick that names something — a brand, or stock with no brand recorded. */
export const picked = (combo?: CombinationValue) => !!(combo?.brand_id || combo?.no_brand);

/** Other brands of a named line, free at any point — "Other brands in stock". */
export const otherBrandsFree = (line: ShelfLine) => !named(line) ? 0
  : line.warehouses.flatMap((w) => w.combinations ?? [])
      .filter((c) => !c.no_brand && combinationKey(c) !== combinationKey(askedFor(line)))
      .reduce((sum, c) => sum + c.available_qty, 0);

/** Free stock with NO brand recorded, at any point — booked in before brands were, so
 *  it can serve any line, recorded as a brand change. */
export const noBrandFree = (line: ShelfLine) =>
  line.warehouses.flatMap((w) => w.combinations ?? [])
    .filter((c) => c.no_brand).reduce((sum, c) => sum + c.available_qty, 0);

/** What ONE combination has free at a point (0 when it holds none). */
export const freeOf = (line: ShelfLine, wh: string, combo?: CombinationValue) => {
  const key = combinationKey(combo);
  return (line.warehouses.find((w) => String(w.warehouse_id) === wh)?.combinations ?? [])
    .filter((c) => combinationKey(c) === key)
    .reduce((sum, c) => sum + c.available_qty, 0);
};

/** What a point holds of each combination, as picker options with quantities. */
export const combosAt = (line: ShelfLine, wh: string) => inStockOptions(
  line.item_id,
  (line.warehouses.find((w) => String(w.warehouse_id) === wh)?.combinations ?? [])
    .map((c) => ({ ...c, qty: c.available_qty })));

/** Free stock of ONE combination at every point that holds it, most first — the
 *  answer to "if I give this brand, where can it come from?". */
export const brandNetwork = <P extends ShelfPoint>(line: { warehouses: P[] }, combo?: CombinationValue) => {
  if (!picked(combo)) return [];
  const key = combinationKey(combo);
  return orderPoints(line.warehouses)
    .map((w) => ({
      warehouse: w,
      qty: (w.combinations ?? []).filter((c) => combinationKey(c) === key)
        .reduce((sum, c) => sum + c.available_qty, 0),
    }))
    .filter((row) => row.qty > 0)
    .sort((a, b) => b.qty - a.qty);
};
