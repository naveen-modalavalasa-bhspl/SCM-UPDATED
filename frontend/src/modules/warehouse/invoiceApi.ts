/**
 * Issue invoices — Warehouse > Invoices (2026-12-10). Types and calls in one place;
 * the rules live in `backend/app/modules/warehouse/issue_invoices.py`.
 */
import { api } from "@/shared/api/client";
import type { TaxMode } from "./invoiceMath";

const BASE = "/api/warehouse/invoices";

export type InvoiceStatus =
  | "DRAFT" | "PENDING_APPROVAL" | "RETURNED" | "APPROVED" | "REJECTED" | "CANCELLED";
export type InvoiceFilter = "ALL" | "NOT_RAISED" | "DRAFT" | "PENDING_APPROVAL" | "RETURNED" | "APPROVED";

export interface InvoiceParty {
  name?: string | null;
  address?: string | null;
  phone?: string | null;
  dl_no?: string | null;
  gstin?: string | null;
  pan?: string | null;
  state?: string | null;
}

export interface InvoiceIssueRow {
  issue_id: number;
  issue_no: string;
  issue_date: string;
  posted_at?: string | null;
  indent_no?: string | null;
  project_id?: number | null;
  project_name?: string | null;
  warehouse_name?: string | null;
  destination_name?: string | null;
  issue_status: string;
  total_items: number;
  total_qty: number;
  total_value: number;
  invoice: null | {
    id: number;
    invoice_no?: string | null;
    status: InvoiceStatus;
    net_payable: number;
    invoice_date: string;
    current_approver_name?: string | null;
    tax_mode: TaxMode;
    decision_note?: string | null;
  };
}

export interface InvoiceIssuePage {
  items: InvoiceIssueRow[];
  total: number;
  page: number;
  size: number;
  counts: Record<InvoiceFilter, number>;
}

/** A line as the form opens on it: everything off the issue, priced off its batch. */
export interface SourceLine {
  key: string;
  issue_item_ids: number[];
  item_id: number;
  item_code?: string | null;
  item_name?: string | null;
  pack?: string | null;
  mrp?: number | null;
  hsn_code?: string | null;
  batch_id?: number | null;
  batch_no?: string | null;
  expiry_date?: string | null;
  qty: number;
  base_rate: number;
  rate_source: "BATCH" | "ITEM_PRICE" | "ISSUE" | "NONE" | "EDITED";
  gst_pct: number;
}

export interface InvoiceDraft {
  existing_invoice_id: number | null;
  existing_invoice_no?: string | null;
  existing_status?: InvoiceStatus;
  issue?: {
    id: number; issue_no: string; issue_date: string; indent_no?: string | null;
    project_name?: string | null; warehouse_name?: string | null;
    destination_name?: string | null; status: string; vehicle_number?: string | null;
    total_items: number; total_qty: number;
  };
  seller?: InvoiceParty;
  buyer?: InvoiceParty;
  destination_key?: string;
  suggestion?: { tax_mode: TaxMode; reason: string };
  next_number?: string | null;
  invoice_date?: string;
  lines?: SourceLine[];
}

export interface InvoiceLine extends Omit<SourceLine, "issue_item_ids"> {
  id: number;
  line_no: number;
  rate: number;
  unit_tax: number;
  taxable_amt: number;
  cgst_pct: number; cgst_amt: number;
  sgst_pct: number; sgst_amt: number;
  igst_pct: number; igst_amt: number;
  total_amt: number;
}

export interface Invoice {
  id: number;
  invoice_no?: string | null;
  invoice_date: string;
  status: InvoiceStatus;
  issue_id: number;
  issue_no?: string | null;
  indent_id?: number | null;
  indent_no?: string | null;
  warehouse_name?: string | null;
  project_name?: string | null;
  destination_name?: string | null;
  tax_mode: TaxMode;
  rate_includes_tax: boolean;
  invoice_type: string;
  round_off: boolean;
  seller: InvoiceParty;
  buyer: InvoiceParty;
  transport?: string | null;
  vehicle_no?: string | null;
  ack_no?: string | null;
  irn_no?: string | null;
  note?: string | null;
  discount_pct: number;
  adjust_amt: number;
  rounding_amt: number;
  sub_total: number;
  discount_amt: number;
  taxable_total: number;
  gst_total: number;
  net_payable: number;
  amount_in_words: string;
  item_count: number;
  unit_count: number;
  slabs: { rate: number | string; taxable: number | string; cgst: number | string;
           sgst: number | string; igst: number | string }[];
  current_approver_name?: string | null;
  submitted_at?: string | null;
  approved_by_name?: string | null;
  approved_at?: string | null;
  decision_note?: string | null;
  created_by_name?: string | null;
  created_at?: string | null;
  lines: InvoiceLine[];
  issue?: InvoiceDraft["issue"];
  source_lines?: SourceLine[];
  can_edit?: boolean;
  can_submit?: boolean;
  can_cancel?: boolean;
  can_act?: boolean;
}

export interface InvoiceWrite {
  issue_id?: number;
  invoice_date: string;
  tax_mode: TaxMode;
  rate_includes_tax: boolean;
  invoice_type: string;
  round_off: boolean;
  discount_pct: number;
  adjust_amt: number;
  seller: InvoiceParty;
  buyer: InvoiceParty;
  transport?: string | null;
  vehicle_no?: string | null;
  ack_no?: string | null;
  irn_no?: string | null;
  note?: string | null;
  lines: { key: string; rate: number; gst_pct: number; mrp?: number | null }[];
  submit: boolean;
}

export interface InvoiceFilterOptions {
  projects: { id: number; name: string }[];
  destinations: { name: string; count: number }[];
}

export interface AckInvoices {
  invoices: Invoice[];
  pending: { id: number; invoice_no?: string | null; issue_no?: string | null }[];
}

export const invoiceApi = {
  issues: (params: Record<string, unknown>) =>
    api.get<InvoiceIssuePage>(`${BASE}/issues`, { params }).then((r) => r.data),
  options: () => api.get<InvoiceFilterOptions>(`${BASE}/options`).then((r) => r.data),
  draft: (issueId: number) =>
    api.get<InvoiceDraft>(`${BASE}/draft/${issueId}`).then((r) => r.data),
  get: (id: number) => api.get<Invoice>(`${BASE}/${id}`).then((r) => r.data),
  create: (body: InvoiceWrite) => api.post<Invoice>(BASE, body).then((r) => r.data),
  update: (id: number, body: InvoiceWrite) =>
    api.put<Invoice>(`${BASE}/${id}`, body).then((r) => r.data),
  submit: (id: number) => api.post<Invoice>(`${BASE}/${id}/submit`).then((r) => r.data),
  decide: (id: number, action: "approve" | "return" | "reject", remarks?: string) =>
    api.post<Invoice>(`${BASE}/${id}/${action}`, { remarks }).then((r) => r.data),
  cancel: (id: number, remarks: string) =>
    api.post<Invoice>(`${BASE}/${id}/cancel`, { remarks }).then((r) => r.data),
  forAcknowledgement: (params: { indent_id?: number; issue_id?: number; dispatch_id?: number }) =>
    api.get<AckInvoices>(`${BASE}/for-acknowledgement`, { params }).then((r) => r.data),
  pdf: (id: number, copy = "ORIGINAL") =>
    api.get<Blob>(`${BASE}/${id}/pdf`, { params: { copy }, responseType: "blob" }).then((r) => r.data),
  excel: (id: number) =>
    api.get<Blob>(`${BASE}/${id}/excel`, { responseType: "blob" }).then((r) => r.data),
};

export const invoiceKeys = {
  all: ["issue-invoices"] as const,
  list: (params: Record<string, unknown>) => ["issue-invoices", "list", params] as const,
  options: ["issue-invoices", "options"] as const,
  one: (id: number) => ["issue-invoices", "one", id] as const,
  draft: (issueId: number) => ["issue-invoices", "draft", issueId] as const,
  ack: (params: object) => ["issue-invoices", "ack", params] as const,
};

/** Words for each state, as the list, the form and the card say them. */
export const INVOICE_STATUS_LABEL: Record<InvoiceStatus | "NOT_RAISED", string> = {
  NOT_RAISED: "Not raised",
  DRAFT: "Draft",
  PENDING_APPROVAL: "Awaiting approval",
  RETURNED: "Returned for correction",
  APPROVED: "Approved",
  REJECTED: "Rejected",
  CANCELLED: "Cancelled",
};

export const RATE_SOURCE_LABEL: Record<SourceLine["rate_source"], string> = {
  BATCH: "Batch rate",
  ITEM_PRICE: "Item purchase price — this batch has no rate",
  ISSUE: "Issue line rate",
  NONE: "No price found — enter one",
  EDITED: "Edited",
};

/** Hands a downloaded file to the browser. */
export function saveFile(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

export const invoiceFileStem = (invoice: Pick<Invoice, "invoice_no" | "id">) =>
  (invoice.invoice_no || `invoice-draft-${invoice.id}`).replace(/[^\w-]+/g, "-");
