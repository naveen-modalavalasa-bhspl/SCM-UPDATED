import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Modal, ModalBody, ModalContent, ModalHeader } from "@heroui/react";
import { BadgeCheck, Clock3, Eye, FileDown, FileSpreadsheet, ReceiptText } from "lucide-react";
import { Button, useToast } from "@/shared/components";
import { useAuth } from "@/shared/auth/AuthContext";
import { fmtDate } from "../format";
import { inr } from "../invoiceMath";
import { invoiceApi, invoiceFileStem, invoiceKeys, saveFile, type Invoice } from "../invoiceApi";
import { InvoiceSheet } from "./InvoiceSheet";

/**
 * The invoice behind a delivery, on the receiving site's Acknowledgement screen.
 *
 * Read-only, exactly as approved — never re-priced — with PDF and Excel. Only for a
 * login holding `issue_invoice.view`; everybody else sees the acknowledgement exactly
 * as before, with no prices on it. Invoices still in approval are named, never priced.
 * It never gates the Acknowledge press.
 */
export function IssueInvoicesPanel({ indentId, issueId, dispatchId }: {
  indentId?: number | null;
  issueId?: number | null;
  dispatchId?: number | null;
}) {
  const { can } = useAuth();
  const allowed = can("issue_invoice.view");
  const params = {
    ...(indentId ? { indent_id: indentId } : {}),
    ...(issueId ? { issue_id: issueId } : {}),
    ...(dispatchId ? { dispatch_id: dispatchId } : {}),
  };
  const any = Object.keys(params).length > 0;
  const query = useQuery({
    queryKey: invoiceKeys.ack(params),
    queryFn: () => invoiceApi.forAcknowledgement(params),
    enabled: allowed && any,
    staleTime: 60_000,
  });
  if (!allowed || !any || !query.data) return null;
  const { invoices, pending } = query.data;
  if (!invoices.length && !pending.length) return null;

  return (
    <section aria-label="Invoices" className="rounded-2xl border border-line bg-content1 p-4 shadow-sm">
      <h2 className="mb-3 flex items-center gap-2 text-sm font-bold text-ink">
        <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand-050 text-brand">
          <ReceiptText className="h-4 w-4" aria-hidden />
        </span>
        {invoices.length === 1 && !pending.length ? "Invoice" : "Invoices"}
        <span className="font-normal text-muted">· view only</span>
      </h2>
      <div className="space-y-2">
        {invoices.map((invoice) => <InvoiceRow key={invoice.id} invoice={invoice} />)}
        {pending.map((row) => (
          <p key={row.id} className="flex items-center gap-2 rounded-xl bg-warn-bg px-3 py-2 text-sm text-warn">
            <Clock3 className="h-4 w-4" aria-hidden />
            Invoice {row.invoice_no ?? ""} for {row.issue_no ?? "this issue"} is awaiting approval — its prices show here once approved.
          </p>
        ))}
      </div>
    </section>
  );
}

function InvoiceRow({ invoice }: { invoice: Invoice }) {
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const download = async (kind: "pdf" | "excel") => {
    try {
      const blob = kind === "pdf" ? await invoiceApi.pdf(invoice.id) : await invoiceApi.excel(invoice.id);
      saveFile(blob, `${invoiceFileStem(invoice)}.${kind === "pdf" ? "pdf" : "xlsx"}`);
    } catch (error) {
      toast.fromError(error);
    }
  };
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line/80 bg-gradient-to-r from-brand-050/60 to-content1 px-3 py-2.5">
      <div className="min-w-0">
        <p className="flex flex-wrap items-center gap-2 text-sm">
          <span className="font-mono font-bold text-ink">{invoice.invoice_no}</span>
          <span className="inline-flex items-center gap-1 rounded-full bg-ok-bg px-2 py-0.5 text-[11px] font-semibold text-ok">
            <BadgeCheck className="h-3 w-3" aria-hidden /> Approved
          </span>
          <span className="text-muted">{fmtDate(invoice.invoice_date)} · {invoice.tax_mode === "IGST" ? "IGST" : "CGST + SGST"}</span>
        </p>
        <p className="mt-0.5 text-xs text-muted">
          {invoice.seller?.name ?? "—"} → {invoice.buyer?.name ?? "—"} · {invoice.item_count} items · {Number(invoice.unit_count).toLocaleString("en-IN")} units
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="mr-1 font-display text-lg font-bold text-brand">₹ {inr(invoice.net_payable)}</span>
        <Button variant="subtle" onClick={() => setOpen(true)}><Eye className="h-4 w-4" /> View</Button>
        <Button variant="subtle" onClick={() => download("pdf")}><FileDown className="h-4 w-4" /> PDF</Button>
        <Button variant="subtle" onClick={() => download("excel")}><FileSpreadsheet className="h-4 w-4" /> Excel</Button>
      </div>
      <Modal isOpen={open} onClose={() => setOpen(false)} size="5xl" scrollBehavior="inside"
             classNames={{ base: "rounded-2xl border border-line/70 max-w-[1200px]" }}>
        <ModalContent>
          <ModalHeader className="text-lg font-bold text-ink">Invoice {invoice.invoice_no}</ModalHeader>
          <ModalBody className="bg-content2/40 pb-6"><InvoiceSheet invoice={invoice} compact /></ModalBody>
        </ModalContent>
      </Modal>
    </div>
  );
}
