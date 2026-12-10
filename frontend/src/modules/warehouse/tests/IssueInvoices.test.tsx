import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";

const held = new Set<string>(["issue_invoice.view", "issue_invoice.create"]);
vi.mock("@/shared/auth/AuthContext", () => ({
  useAuth: () => ({ can: (code: string) => held.has(code) }),
}));

const api = vi.hoisted(() => ({
  issues: vi.fn(),
  options: vi.fn(),
  draft: vi.fn(),
  get: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  forAcknowledgement: vi.fn(),
  pdf: vi.fn(),
  excel: vi.fn(),
}));
vi.mock("../invoiceApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../invoiceApi")>();
  return { ...actual, invoiceApi: { ...actual.invoiceApi, ...api } };
});

import { ToastProvider } from "@/shared/components";
import IssueInvoices from "../pages/IssueInvoices";
import IssueInvoicePage from "../pages/IssueInvoicePage";
import { IssueInvoicesPanel } from "../components/IssueInvoicesPanel";

const wrap = (ui: ReactNode, path: string) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ToastProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/warehouse/invoices" element={ui} />
          <Route path="/warehouse/invoices/new" element={ui} />
          <Route path="/warehouse/invoices/:id" element={<p>Opened invoice</p>} />
          <Route path="/ack" element={ui} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  </QueryClientProvider>
);

const SOURCE = [
  { key: "1:10", issue_item_ids: [1], item_id: 1, item_code: "MED-1", item_name: "THIAMIN TAB",
    pack: "15S", mrp: null, hsn_code: "30045090", batch_id: 10, batch_no: "10TTH053",
    expiry_date: "2028-07-31", qty: 2, base_rate: 241.49, rate_source: "BATCH", gst_pct: 5 },
  { key: "2:11", issue_item_ids: [2], item_id: 2, item_code: "MED-2", item_name: "TOPAZ 50MG TAB",
    pack: "15S", mrp: null, hsn_code: "30049099", batch_id: 11, batch_no: "K2600356",
    expiry_date: "2028-01-31", qty: 4, base_rate: 219.65, rate_source: "BATCH", gst_pct: 5 },
];

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  held.clear();
  ["issue_invoice.view", "issue_invoice.create"].forEach((c) => held.add(c));
  api.options.mockResolvedValue({ projects: [{ id: 1, name: "AP-104 MMU" }], destinations: [{ name: "Satrasala LIP", count: 1 }] });
});

describe("Warehouse > Invoices list", () => {
  it("lists posted issues and offers Create invoice where none is raised", async () => {
    api.issues.mockResolvedValue({
      items: [
        { issue_id: 45, issue_no: "WHI0045", issue_date: "2026-12-05", project_name: "AP-104 MMU",
          destination_name: "Satrasala LIP", issue_status: "ISSUED", total_items: 2, total_qty: 6,
          total_value: 0, invoice: null },
        { issue_id: 41, issue_no: "WHI0041", issue_date: "2026-12-04", project_name: "108",
          destination_name: "Hyderabad", issue_status: "ISSUED", total_items: 1, total_qty: 1,
          total_value: 0, invoice: { id: 9, invoice_no: "TR00305", status: "APPROVED", net_payable: 8400,
            invoice_date: "2026-12-04", tax_mode: "IGST" } },
      ],
      total: 2, page: 1, size: 20,
      counts: { NOT_RAISED: 1, DRAFT: 0, PENDING_APPROVAL: 0, RETURNED: 0, APPROVED: 1, ALL: 2 },
    });
    render(wrap(<IssueInvoices />, "/warehouse/invoices"));
    expect((await screen.findAllByText("WHI0045")).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: /Create invoice/ }).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/TR00305/).length).toBeGreaterThan(0);
    // It opens on what still needs an invoice.
    expect(api.issues).toHaveBeenCalledWith(expect.objectContaining({ invoice_status: "NOT_RAISED" }));
  });

  it("filters by a queue tile", async () => {
    api.issues.mockResolvedValue({ items: [], total: 0, page: 1, size: 20,
      counts: { NOT_RAISED: 0, DRAFT: 2, PENDING_APPROVAL: 0, RETURNED: 0, APPROVED: 0, ALL: 2 } });
    render(wrap(<IssueInvoices />, "/warehouse/invoices"));
    fireEvent.click(await screen.findByText("Drafts"));
    await waitFor(() =>
      expect(api.issues).toHaveBeenCalledWith(expect.objectContaining({ invoice_status: "DRAFT" })));
  });
});

describe("Creating an invoice", () => {
  beforeEach(() => {
    api.draft.mockResolvedValue({
      existing_invoice_id: null,
      issue: { id: 45, issue_no: "WHI0045", issue_date: "2026-12-05", status: "ISSUED", total_items: 2, total_qty: 6,
               destination_name: "Satrasala LIP" },
      seller: { name: "BAVYA HEALTH SERVICES PVT LTD", gstin: "37AADCB5486B1ZR" },
      buyer: { name: "Satrasala LIP", gstin: "37AADCB5486B1ZR" },
      suggestion: { tax_mode: "CGST_SGST", reason: "Both GSTINs start with 37 — same state" },
      next_number: "TR00309", invoice_date: "2026-12-05", lines: SOURCE,
    });
  });

  it("asks CGST + SGST or IGST first, suggesting one and saying why", async () => {
    render(wrap(<IssueInvoicePage />, "/warehouse/invoices/new?issue=45"));
    expect(await screen.findByText("How is tax charged on this invoice?")).toBeInTheDocument();
    expect(screen.getByText(/Both GSTINs start with 37/)).toBeInTheDocument();
    expect(screen.getByText("Suggested")).toBeInTheDocument();
  });

  it("prices off the batch and confirms twice before submitting", async () => {
    api.create.mockResolvedValue({ id: 7, invoice_no: "TR00309", status: "PENDING_APPROVAL",
      net_payable: 1429.64, current_approver_name: "RM" });
    render(wrap(<IssueInvoicePage />, "/warehouse/invoices/new?issue=45"));
    fireEvent.click(await screen.findByRole("radio", { name: /IGST/ }));
    fireEvent.click(screen.getByRole("button", { name: /Continue with IGST/ }));

    // Batch rate 241.49 + 5% = 253.56, tax included, with the split shown under it.
    const rate = await screen.findByLabelText("Rate of THIAMIN TAB");
    expect((rate as HTMLInputElement).value).toBe("253.56");
    expect(screen.getAllByText(/241\.49/).length).toBeGreaterThan(0);
    // 507.12 + 922.52 = 1,429.64
    expect(screen.getAllByText(/1,429\.64/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: /Review & submit/ }));
    const review = await screen.findByText(/Step 1 of 2/);
    expect(review).toBeInTheDocument();
    expect(api.create).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /Looks right/ }));
    expect(await screen.findByText(/Step 2 of 2/)).toBeInTheDocument();
    expect(api.create).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /Yes, submit/ }));
    await waitFor(() => expect(api.create).toHaveBeenCalledTimes(1));
    const body = api.create.mock.calls[0][0];
    expect(body).toMatchObject({ issue_id: 45, tax_mode: "IGST", rate_includes_tax: true, submit: true });
    expect(body.lines).toEqual([
      expect.objectContaining({ key: "1:10", rate: 253.56, gst_pct: 5 }),
      expect.objectContaining({ key: "2:11", rate: 230.63, gst_pct: 5 }),
    ]);
  });

  it("keeps the money when the tax-included switch is turned off", async () => {
    render(wrap(<IssueInvoicePage />, "/warehouse/invoices/new?issue=45"));
    fireEvent.click(await screen.findByRole("button", { name: /Continue with CGST/ }));
    const toggle = await screen.findByLabelText("Rate includes tax");
    fireEvent.click(toggle);
    await waitFor(() =>
      expect((screen.getByLabelText("Rate of THIAMIN TAB") as HTMLInputElement).value).toBe("241.49"));
  });

  it("opens the existing invoice instead of raising a second one", async () => {
    api.draft.mockResolvedValue({ existing_invoice_id: 7, existing_invoice_no: "TR00309", existing_status: "DRAFT" });
    render(wrap(<IssueInvoicePage />, "/warehouse/invoices/new?issue=45"));
    expect(await screen.findByText("Opened invoice")).toBeInTheDocument();
  });
});

describe("The invoice on an acknowledgement", () => {
  const approved = {
    id: 7, invoice_no: "TR00309", invoice_date: "2026-12-05", status: "APPROVED", issue_id: 45,
    tax_mode: "CGST_SGST", rate_includes_tax: true, invoice_type: "Credit", round_off: false,
    seller: { name: "BAVYA" }, buyer: { name: "Satrasala LIP" }, discount_pct: 5, adjust_amt: 0,
    rounding_amt: 0, sub_total: 4997.42, discount_amt: 249.87, taxable_total: 4521.48, gst_total: 226.07,
    net_payable: 4747.55, amount_in_words: "Four Thousand…", item_count: 6, unit_count: 23, slabs: [], lines: [],
  };

  it("is not there at all without the invoice permission", async () => {
    held.clear();
    const { container } = render(wrap(<IssueInvoicesPanel indentId={3} />, "/ack"));
    await new Promise((r) => setTimeout(r, 20));
    expect(api.forAcknowledgement).not.toHaveBeenCalled();
    expect(container.querySelector("section")).toBeNull();
  });

  it("shows the approved invoice read-only, with PDF and Excel, and names a pending one", async () => {
    api.forAcknowledgement.mockResolvedValue({
      invoices: [approved], pending: [{ id: 8, invoice_no: "TR00310", issue_no: "WHI0046" }],
    });
    render(wrap(<IssueInvoicesPanel indentId={3} />, "/ack"));
    const panel = await screen.findByRole("region", { name: "Invoices" });
    expect(within(panel).getByText("TR00309")).toBeInTheDocument();
    expect(within(panel).getByText(/4,747\.55/)).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: /PDF/ })).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: /Excel/ })).toBeInTheDocument();
    expect(within(panel).getByText(/TR00310 for WHI0046 is awaiting approval/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: /Edit|Approve/ })).toBeNull();
    expect(api.forAcknowledgement).toHaveBeenCalledWith({ indent_id: 3 });
  });
});
