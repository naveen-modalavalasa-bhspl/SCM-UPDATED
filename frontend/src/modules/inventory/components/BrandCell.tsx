import { CombinationTag, combinationLabel } from "@/shared/combination";

/** Which brand a stock row is (2026-12-13) — Stock Balance and Stock Ledger alike. */
type Branded = {
  brand_id?: number | null; variant_id?: number | null; model_id?: number | null;
  brand_name?: string | null; variant_name?: string | null; model_name?: string | null;
};

/** A row's brand in words — "Dell · Wireless", or "No brand" for stock booked in
 *  before brands were recorded. Never blank: a blank reads as "same as above". */
export const brandWords = (r: Branded) =>
  r.brand_id ? combinationLabel(r) || `Brand ${r.brand_id}` : "No brand";

/** The brand of a stock row, drawn the one way the app draws a combination. */
export function BrandCell({ value, className = "" }: { value: Branded; className?: string }) {
  return value.brand_id
    ? <CombinationTag value={value} className={className} />
    : <CombinationTag value={{ no_brand: true }} className={className} />;
}
