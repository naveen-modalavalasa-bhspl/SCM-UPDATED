import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import { readTruncation } from "@/shared/api/lookup";
import {
  ITEM_CATALOG_KEY, catalogOption, itemLabel, linkItemCatalogToMasters, type CatalogItem,
} from "./itemCatalog";

const item: CatalogItem = {
  id: 7, code: "101010-0004", name: "Absorbant Cotton", uom_code: "pack",
  category_id: 3, category_name: "Consumables", brand_name: "Jaycot",
  tax_percent: 12, description: null,
};

describe("item catalog", () => {
  it("reads an item as CODE — Name, with unit, category and brand underneath", () => {
    expect(itemLabel(item)).toBe("101010-0004 — Absorbant Cotton");
    expect(catalogOption(item)).toEqual({
      value: 7,
      label: "101010-0004 — Absorbant Cotton",
      code: "101010-0004",
      name: "Absorbant Cotton",
      hint: "pack · Consumables · Jaycot",
    });
    expect(catalogOption({ ...item, uom_code: null, category_name: null, brand_name: null }).hint)
      .toBeUndefined();
  });

  it("refreshes the catalog when anything refreshes the item master", async () => {
    const qc = new QueryClient();
    qc.setQueryData(ITEM_CATALOG_KEY, [item]);
    qc.setQueryData(["masters", "items", { page: 1 }], { items: [] });
    qc.setQueryData(["masters", "brands"], { items: [] });
    const stop = linkItemCatalogToMasters(qc);

    await qc.invalidateQueries({ queryKey: ["masters", "brands"] });
    await Promise.resolve();
    expect(qc.getQueryState(ITEM_CATALOG_KEY)?.isInvalidated).toBe(false);

    await qc.invalidateQueries({ queryKey: ["masters", "items"] });
    await Promise.resolve();
    expect(qc.getQueryState(ITEM_CATALOG_KEY)?.isInvalidated).toBe(true);
    stop();
  });

  it("refreshes once for a save that invalidates several item queries", async () => {
    const qc = new QueryClient();
    qc.setQueryData(ITEM_CATALOG_KEY, [item]);
    qc.setQueryData(["masters", "items", "a"], 1);
    qc.setQueryData(["masters", "items", "b"], 2);
    const spy = vi.spyOn(qc, "invalidateQueries");
    const stop = linkItemCatalogToMasters(qc);
    await qc.invalidateQueries({ queryKey: ["masters", "items"] });
    await Promise.resolve();
    const catalogCalls = spy.mock.calls.filter(([filters]) =>
      JSON.stringify(filters?.queryKey) === JSON.stringify(ITEM_CATALOG_KEY));
    expect(catalogCalls).toHaveLength(1);
    stop();
  });
});

describe("lookup truncation", () => {
  it("reads the server's cut off the response headers", () => {
    expect(readTruncation({ "x-result-truncated": "true", "x-result-limit": "1000" }))
      .toEqual({ truncated: true, limit: 1000 });
    expect(readTruncation({})).toEqual({ truncated: false, limit: null });
    expect(readTruncation(undefined)).toEqual({ truncated: false, limit: null });
  });
});
