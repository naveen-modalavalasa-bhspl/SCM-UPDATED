import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/shared/api/client", () => ({
  api: { get: vi.fn().mockResolvedValue({ data: [] }), post: vi.fn() },
}));

vi.mock("@/shared/auth/AuthContext", () => ({
  useAuth: () => ({ can: () => true, user: { id: 1 } }),
}));

// The document-number card draws its own series; it is not what is tested here.
vi.mock("@/shared/components", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/shared/components")>();
  return { ...actual, DocumentNumberCard: () => null };
});

const getInwardCorrectionPlan = vi.fn();
const createStockAdjustment = vi.fn();
vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getInwardCorrectionPlan: (...a: unknown[]) => getInwardCorrectionPlan(...a),
    createStockAdjustment: (...a: unknown[]) => createStockAdjustment(...a),
    getWarehouses: vi.fn().mockResolvedValue([{ id: 1, code: "WH", name: "Main Store" }]),
    getAuditItems: vi.fn().mockResolvedValue([]),
    getAuditLots: vi.fn().mockResolvedValue([]),
  };
});

import StockAuditFormPage from "../pages/StockAuditFormPage";

const lot = (over = {}) => ({
  batch_id: 0, bin_id: 4, batch_no: null, expiry_date: null, bin_code: "A-1", bin_name: "A-1",
  system_qty: 100, reserved_qty: 0, mode: "QUANTITY", tracking: "NONE",
  brand_id: 0, variant_id: 0, model_id: 0, brand_name: null, variant_name: null,
  model_name: null, mixed: false, write_off: 0, ...over,
});

const plan = (mode: "adjust" | "cancel") => ({
  mode,
  receipt: {
    receipt_id: 1, grn_no: "GRN-OLD", grn_date: "2026-10-02", receipt_type: "PURCHASE",
    status: "COMPLETED", po_id: 5, po_no: "PO-5", vendor_name: "Acme", invoice_no: "INV-1",
    warehouse_id: 1, warehouse_name: "Main Store", total_accepted_qty: 100,
    adjustable_total: 100, can_cancel: true, cancel_blocked_reason: null,
  },
  lines: [{
    line_id: 11, line_no: 1, item_id: 7, item_code: "CBL-1", item_name: "Patch cable",
    uom_code: "NOS", batch_id: 0, batch_no: null, bin_code: null, accepted_qty: 100,
    corrected_qty: 0, pending_qty: 0, on_shelf_qty: 100, adjustable_qty: 100,
    issued_or_moved_qty: 0,
    item: { item_id: 7, item_code: "CBL-1", item_name: "Patch cable", uom_code: "NOS",
            system_qty: 100, reserved_qty: 0, tracking: "NONE" },
    lots: [lot({ write_off: mode === "cancel" ? 100 : 0 })],
  }],
});

const renderAt = (search: string) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[`/inventory/adjustments/new${search}`]}>
        <Routes>
          <Route path="/inventory/adjustments/new" element={<StockAuditFormPage />} />
          <Route path="/inventory/adjustments" element={<div>list</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );

beforeEach(() => {
  getInwardCorrectionPlan.mockReset();
  createStockAdjustment.mockReset();
  createStockAdjustment.mockResolvedValue({ id: 9, adjustment_no: "ADJ-9", status: "PENDING_APPROVAL" });
});

describe("Stock audit form, opened from an inward", () => {
  it("asks the server for the plan of that inward in the chosen mode", async () => {
    getInwardCorrectionPlan.mockResolvedValue(plan("cancel"));
    renderAt("?inward=1&mode=cancel");
    await waitFor(() => expect(getInwardCorrectionPlan).toHaveBeenCalledWith(1, "cancel"));
  });

  it("fills itself from the plan and names the inward it corrects", async () => {
    getInwardCorrectionPlan.mockResolvedValue(plan("cancel"));
    renderAt("?inward=1&mode=cancel");
    expect(await screen.findByText("Patch cable")).toBeInTheDocument();
    expect(screen.getAllByText(/GRN-OLD/).length).toBeGreaterThan(0);
    // A whole inward coming off: counted is what is left, nothing.
    expect(screen.getByLabelText("Counted CBL-1")).toHaveValue(0);
    // The reason is fixed, not chosen, and no item can be added past the plan.
    expect(screen.queryByRole("radiogroup", { name: /write-off reason/i })).toBeNull();
    expect(screen.getAllByText("Inward correction").length).toBeGreaterThan(0);
  });

  it("in adjust mode starts every lot at what the system holds, for the user to count", async () => {
    getInwardCorrectionPlan.mockResolvedValue(plan("adjust"));
    renderAt("?inward=1&mode=adjust");
    await screen.findByText("Patch cable");
    expect(screen.getByLabelText("Counted CBL-1")).toHaveValue(100);
  });

  it("submits an INWARD_CORRECTION naming the inward and each line it corrects", async () => {
    getInwardCorrectionPlan.mockResolvedValue(plan("cancel"));
    renderAt("?inward=1&mode=cancel");
    await screen.findByText("Patch cable");

    fireEvent.click(await screen.findByRole("button", { name: /submit for approval/i }));

    await waitFor(() => expect(createStockAdjustment).toHaveBeenCalledTimes(1));
    const body = createStockAdjustment.mock.calls[0][0];
    expect(body).toMatchObject({
      warehouse_id: 1, reason: "INWARD_CORRECTION", source_type: "RECEIPT", source_id: 1,
    });
    expect(body.items).toHaveLength(1);
    expect(body.items[0]).toMatchObject({
      item_id: 7, source_line_id: 11, physical_qty: 0, bin_id: 4,
    });
  });

  it("an ordinary audit still offers its reasons and sends no source", async () => {
    renderAt("");
    expect(await screen.findByRole("radiogroup", { name: /write-off reason/i })).toBeInTheDocument();
    expect(getInwardCorrectionPlan).not.toHaveBeenCalled();
  });
});
