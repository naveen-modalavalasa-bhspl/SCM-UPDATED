import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/shared/api/client", () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));
vi.mock("@/shared/auth/AuthContext", () => ({
  useAuth: () => ({ can: () => true }),
}));

import { api } from "@/shared/api/client";
import { BatchDemandView } from "../components/BatchDemandView";
import type { BatchDemandItem } from "../types";

const mockGet = api.get as unknown as ReturnType<typeof vi.fn>;
const mockPost = api.post as unknown as ReturnType<typeof vi.fn>;

/**
 * The monthly case (2026-12-13): two lab indents ask for 20 Logitech mice; the
 * central store holds 30 Dell and no Logitech. The single-indent screen could give
 * Dell; this one could not, and the save refused it — "only 0 is free".
 */
const LOGITECH = { brand_id: 7, brand_name: "Logitech", variant_id: 0, model_id: 0 };
const ITEM: BatchDemandItem = {
  item_id: 42, item_code: "ITM-GEN-0042", item_name: "USB mouse", uom_code: "NOS",
  uom_decimals: 0, indent_count: 2, urgent_count: 0, total_demand: 20,
  available_total: 30, main_available_qty: 30, shortfall: 0,
  warehouses: [{
    warehouse_id: 1, warehouse_name: "Central WH", warehouse_type: "MAIN", available_qty: 30,
    combinations: [{ brand_id: 9, brand_name: "Dell", variant_id: 0, model_id: 0, available_qty: 30 }],
  }],
  demand: [
    { indent_id: 1, indent_no: "IND-M-1", indent_item_id: 101, pending_qty: 14,
      requested_by_name: "Lab 1", priority: "NORMAL", ...LOGITECH },
    { indent_id: 2, indent_no: "IND-M-2", indent_item_id: 102, pending_qty: 6,
      requested_by_name: "Lab 2", priority: "NORMAL", ...LOGITECH },
  ],
};

function draw() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <BatchDemandView />
    </QueryClientProvider>,
  );
}

async function openRow() {
  const header = await screen.findByText("USB mouse");
  fireEvent.click(header.closest("button")!);
}

beforeEach(() => {
  mockGet.mockReset();
  mockPost.mockReset();
  mockGet.mockImplementation(() => Promise.resolve({ data: { items: [ITEM] } }));
  mockPost.mockImplementation(() => Promise.resolve({
    data: { created_count: 2, created_indent_ids: [1, 2], failed: [] } }));
});

describe("a monthly cycle can give another brand", () => {
  it("says what the cycle asked for, by brand", async () => {
    draw();
    const asked = await screen.findByLabelText("Brands asked for");
    expect(asked.textContent).toContain("Logitech");
    expect(asked.textContent).toContain("20");
  });

  it("says the shelf has none of the asked brand, and offers what it has", async () => {
    draw();
    await openRow();
    const note = await screen.findByRole("note");
    expect(note.textContent).toContain("No Logitech free at this point for 2 of these indents");
    expect(screen.getByRole("button", { name: /Dell\s*30/ })).toBeTruthy();
  });

  it("sends Dell, with the reason, on every indent that asked for Logitech", async () => {
    draw();
    await openRow();
    fireEvent.click(await screen.findByRole("button", { name: /Dell\s*30/ }));
    fireEvent.change(await screen.findByLabelText("Reason for the brand change"),
                     { target: { value: "Logitech out of stock, same spec" } });
    fireEvent.click(screen.getByRole("button", { name: /Submit all 2/ }));

    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    const [url, body] = mockPost.mock.calls[0];
    expect(url).toBe("/api/allocations/batch");
    const decisions = body.allocations.flatMap(
      (a: { decisions: unknown[] }) => a.decisions) as Record<string, unknown>[];
    expect(decisions).toHaveLength(2);
    for (const d of decisions) {
      expect(d.brand_id).toBe(9);
      expect(d.warehouse_id).toBe(1);
      expect(d.substitution_reason).toBe("Logitech out of stock, same spec");
    }
    expect(decisions.map((d) => d.quantity)).toEqual([14, 6]);
  });

  it("left on 'as each indent asked' it sends no brand — exactly as before", async () => {
    draw();
    await openRow();
    fireEvent.click(screen.getByRole("button", { name: /Submit all 2/ }));
    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    const decisions = mockPost.mock.calls[0][1].allocations.flatMap(
      (a: { decisions: unknown[] }) => a.decisions) as Record<string, unknown>[];
    for (const d of decisions) expect(d.brand_id).toBeUndefined();
  });
});
