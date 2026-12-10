import { Combobox, filterComboOptions, type ComboOption } from "@/shared/components/Combobox";

/**
 * The item dropdown. Since 2026-12-10 it is the shared `Combobox` (skeleton rows,
 * lazy drawing, keyboard, highlighted matches, counts) — kept under this name so
 * every screen that imported it keeps working unchanged. New screens import
 * `Combobox` from `@/shared/components`, and read their items from the shared
 * catalog (`@/shared/catalog/itemCatalog`).
 */
export type ItemOption = ComboOption<number>;

export function filterItemOptions(options: ItemOption[], query: string): ItemOption[] {
  return filterComboOptions(options, query);
}

export function ItemCombobox(props: Omit<Parameters<typeof Combobox<number>>[0], "noun">
  & { noun?: string }) {
  return <Combobox<number> noun="item" placeholder="Type or select an item…" {...props} />;
}
