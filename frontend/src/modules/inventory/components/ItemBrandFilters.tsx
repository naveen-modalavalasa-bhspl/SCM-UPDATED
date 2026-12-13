import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { useCombinationOptions } from "@/shared/combination";
import { FilterSelect } from "./FilterBar";
import { getBrandOptions, getCatalogItems } from "../api";

/** The value the brand filter holds for stock booked in before brands were recorded. */
export const NO_BRAND = "0";

/**
 * Item and Brand, the two filters Stock Balance and Stock Ledger share (2026-12-13).
 *
 * - **Item** lists the catalogue, searchable by name or code.
 * - **Brand** lists the brands OF THAT ITEM once one is picked (from its combinations),
 *   else every brand in the masters — plus "No brand", because stock received before
 *   brands were recorded is its own row everywhere and must be findable like any brand.
 *
 * Picking another item clears a brand the new item does not carry, so the two can
 * never combine into a filter that can only ever answer "nothing".
 */
export function ItemBrandFilters({ itemId, onItem, brandId, onBrand }: {
  itemId: string;
  onItem: (itemId: string) => void;
  brandId: string;
  onBrand: (brandId: string) => void;
}) {
  const items = useQuery({
    queryKey: ["catalog-items"], queryFn: getCatalogItems, staleTime: 5 * 60_000,
  });
  const itemCombos = useCombinationOptions(itemId ? [Number(itemId)] : []);
  const allBrands = useQuery({
    queryKey: ["brand-options"], queryFn: getBrandOptions, staleTime: 5 * 60_000,
    enabled: !itemId,
  });

  const brandOptions = useMemo(() => {
    const named = itemId
      ? [...new Map((itemCombos.data?.[itemId] ?? [])
          .filter((c) => c.brand_id)
          .map((c) => [String(c.brand_id), c.brand_name ?? `Brand ${c.brand_id}`])).entries()]
      : (allBrands.data ?? []).filter((b) => b.is_active !== false)
          .map((b) => [String(b.id), b.name] as [string, string]);
    return [
      ...named.sort((a, b) => a[1].localeCompare(b[1])).map(([value, label]) => ({ value, label })),
      { value: NO_BRAND, label: "No brand recorded" },
    ];
  }, [itemId, itemCombos.data, allBrands.data]);

  const itemOptions = useMemo(
    () => (items.data ?? []).map((i) => ({ value: String(i.id), label: `${i.name} · ${i.code}` })),
    [items.data],
  );

  return (
    <>
      <FilterSelect
        value={itemId}
        onChange={(next) => {
          onItem(next);
          // A brand this item does not carry would filter to nothing.
          if (next && brandId && brandId !== NO_BRAND) onBrand("");
        }}
        placeholder="All items"
        options={itemOptions}
      />
      <FilterSelect value={brandId} onChange={onBrand} placeholder="All brands" options={brandOptions} />
    </>
  );
}
