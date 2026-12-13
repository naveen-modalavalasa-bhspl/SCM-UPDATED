import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/shared/api/client", () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));

import { api } from "@/shared/api/client";
import { getStockBalances, getStockGroups, getStockLedger } from "../api";
import { BrandCell, brandWords } from "../components/BrandCell";

const mockGet = api.get as unknown as ReturnType<typeof vi.fn>;
const page = <T,>(items: T[]) => ({ data: { items, total: items.length, page: 1, size: 20 } });

/** One lot — mouse, batch B-11 — holding 6 Logitech and 4 Dell: two balance rows. */
const lot = (brand_id: number, brand_name: string | null, total_qty: number) => ({
  id: brand_id + 1, warehouse_id: 1, item_id: 42, item_code: "ITM-GEN-0011",
  item_name: "USB mouse", batch_no: "B-11", batch_id: 11, bin_id: 0,
  total_qty, available_qty: total_qty, reserved_qty: 0, brand_id, brand_name,
});

beforeEach(() => mockGet.mockReset());

describe("stock read by brand", () => {
  it("keeps each lot row's brand — dropping it is why two brands looked identical", async () => {
    mockGet.mockResolvedValueOnce(page([lot(7, "Logitech", 6), lot(9, "Dell", 4)]));
    const { items } = await getStockBalances();
    expect(items.map((r) => [r.brand_name, r.physical_qty])).toEqual([["Logitech", 6], ["Dell", 4]]);
  });

  it("carries the brand that moved onto each ledger row", async () => {
    mockGet.mockResolvedValueOnce(page([{
      id: 1, warehouse_id: 1, item_id: 42, direction: "OUT", quantity: 1, balance_after: 3,
      brand_id: 9, brand_name: "Dell", created_at: "2026-12-13T10:00:00",
    }]));
    const { items } = await getStockLedger();
    expect(items[0].brand_name).toBe("Dell");
  });

  it("sends the brand filter, and asks for the Brand view by name", async () => {
    mockGet.mockResolvedValue(page([]));
    await getStockGroups({ brand_ids: "9", by_brand: true, item_id: 42 });
    expect(mockGet).toHaveBeenCalledWith("/api/stock/grouped", {
      params: expect.objectContaining({ brand_ids: "9", by_brand: true, item_id: 42 }),
    });
  });

  it("names stock with no brand recorded, never leaving the cell blank", () => {
    render(<><BrandCell value={{ brand_id: 0 }} /><BrandCell value={{ brand_id: 9, brand_name: "Dell" }} /></>);
    expect(screen.getByText("No brand")).toBeTruthy();
    expect(screen.getByText("Dell")).toBeTruthy();
    expect(brandWords({ brand_id: 0 })).toBe("No brand");
    expect(brandWords({ brand_id: 9, brand_name: "Dell", variant_name: "Wireless" })).toBe("Dell · Wireless");
  });
});
