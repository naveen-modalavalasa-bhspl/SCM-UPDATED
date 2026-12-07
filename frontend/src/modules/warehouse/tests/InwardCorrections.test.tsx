import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/shared/api/client", () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));

vi.mock("@/shared/auth/AuthContext", () => ({
  useAuth: () => ({ can: () => true, user: { id: 1 } }),
}));

const listInwardCorrections = vi.fn();
vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    listInwardCorrections: (...args: unknown[]) => listInwardCorrections(...args),
    warehouseOptions: vi.fn().mockResolvedValue([{ id: 1, name: "Main Store" }]),
    allWarehouseOptions: vi.fn().mockResolvedValue([{ id: 1, name: "Main Store" }]),
  };
});

import { ToastProvider } from "@/shared/components";
import InwardCorrections from "../pages/InwardCorrections";

const line = (over = {}) => ({
  line_id: 11, line_no: 1, item_id: 7, item_code: "CBL-1", item_name: "Patch cable",
  uom_code: "NOS", batch_id: 0, batch_no: null, accepted_qty: 100, corrected_qty: 0,
  pending_qty: 0, on_shelf_qty: 100, adjustable_qty: 100, issued_or_moved_qty: 0, ...over,
});

const row = (over = {}) => ({
  receipt_id: 1, grn_no: "GRN-OLD", grn_date: "2026-10-02", receipt_type: "PURCHASE",
  status: "COMPLETED", po_id: 5, po_no: "PO-5", vendor_name: "Acme", invoice_no: "INV-1",
  warehouse_id: 1, warehouse_name: "Main Store", total_accepted_qty: 100,
  adjustable_total: 100, can_cancel: true, cancel_blocked_reason: null,
  lines: [line()], ...over,
});

const Where = () => {
  const loc = useLocation();
  return <div data-testid="where">{loc.pathname}{loc.search}</div>;
};

const renderPage = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ToastProvider>
        <MemoryRouter initialEntries={["/warehouse/inward-corrections"]}>
          <Routes>
            <Route path="/warehouse/inward-corrections" element={<InwardCorrections />} />
            <Route path="/inventory/adjustments/new" element={<Where />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );

beforeEach(() => {
  listInwardCorrections.mockReset();
});

describe("InwardCorrections", () => {
  it("lists the inwards in the order the server sends them, oldest first", async () => {
    listInwardCorrections.mockResolvedValue({
      items: [row(), row({ receipt_id: 2, grn_no: "GRN-NEW", grn_date: "2026-11-20" })],
      total: 2, page: 1, size: 20,
    });
    renderPage();
    await waitFor(() => expect(screen.getAllByText("GRN-OLD").length).toBeGreaterThan(0));
    const text = document.body.textContent ?? "";
    expect(text.indexOf("GRN-OLD")).toBeLessThan(text.indexOf("GRN-NEW"));
  });

  it("shows what a line booked in and what it can still give back", async () => {
    listInwardCorrections.mockResolvedValue({
      items: [row({ lines: [line({ accepted_qty: 100, adjustable_qty: 30 })], adjustable_total: 30,
        can_cancel: false,
        cancel_blocked_reason: "CBL-1: only 30 of 100 is still in the warehouse." })],
      total: 1, page: 1, size: 20,
    });
    renderPage();
    await screen.findAllByText("GRN-OLD");        // the row, not the explanatory banner
    // fmtQty prints two decimals: booked 100.00, can give back 30.00.
    expect(screen.getAllByText("100.00").length).toBeGreaterThan(0);
    expect(screen.getAllByText("30.00").length).toBeGreaterThan(0);
  });

  it("opens the audit form pre-filled for the inward when Adjust is pressed", async () => {
    listInwardCorrections.mockResolvedValue({ items: [row()], total: 1, page: 1, size: 20 });
    renderPage();
    const adjust = (await screen.findAllByRole("button", { name: "Adjust" }))[0];
    fireEvent.click(adjust);
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe(
        "/inventory/adjustments/new?inward=1&mode=adjust"));
  });

  it("opens the cancel plan when Cancel inward is pressed on an inward that can be cancelled", async () => {
    listInwardCorrections.mockResolvedValue({ items: [row()], total: 1, page: 1, size: 20 });
    renderPage();
    const cancel = (await screen.findAllByRole("button", { name: "Cancel inward" }))[0];
    fireEvent.click(cancel);
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe(
        "/inventory/adjustments/new?inward=1&mode=cancel"));
  });

  it("will not cancel an inward whose goods have partly gone, and says why", async () => {
    listInwardCorrections.mockResolvedValue({
      items: [row({ can_cancel: false,
        cancel_blocked_reason: "CBL-1: only 30 of 100 is still in the warehouse." })],
      total: 1, page: 1, size: 20,
    });
    renderPage();
    const cancel = (await screen.findAllByRole("button", { name: "Cancel inward" }))[0];
    expect(cancel).toBeDisabled();
    expect(cancel).toHaveAttribute("title", expect.stringContaining("only 30 of 100"));
  });

  it("will not adjust an inward with nothing left in the warehouse", async () => {
    listInwardCorrections.mockResolvedValue({
      items: [row({ adjustable_total: 0, can_cancel: false,
        lines: [line({ adjustable_qty: 0, on_shelf_qty: 0 })] })],
      total: 1, page: 1, size: 20,
    });
    renderPage();
    const adjust = (await screen.findAllByRole("button", { name: "Adjust" }))[0];
    expect(adjust).toBeDisabled();
  });

  it("asks the server only for inwards with stock by default, and for all when asked", async () => {
    listInwardCorrections.mockResolvedValue({ items: [row()], total: 1, page: 1, size: 20 });
    renderPage();
    await waitFor(() => expect(listInwardCorrections).toHaveBeenCalled());
    expect(listInwardCorrections.mock.calls[0][0]).toMatchObject({ has_stock: true });

    fireEvent.click(screen.getByLabelText(/only inwards with stock/i));
    await waitFor(() =>
      expect(listInwardCorrections.mock.calls.at(-1)?.[0]).toMatchObject({ has_stock: false }));
  });
});
