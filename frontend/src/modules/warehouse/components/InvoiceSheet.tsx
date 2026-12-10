import { BadgeCheck, Clock3, FileWarning } from "lucide-react";
import { fmtDate } from "../format";
import { inr, pctText } from "../invoiceMath";
import type { Invoice } from "../invoiceApi";

/**
 * An issue invoice drawn the way the paper bill reads (TR00309): GST INVOICE, the
 * seller on the left, TO in the middle, the invoice facts on the right, the line
 * table with CGST/SGST (or IGST) two columns each, then the slab summary, the counts,
 * the totals and NET PAYABLE, the amount in words, IRN NO and "For <seller>".
 *
 * Read-only. The same drawing is the form's review step, the invoice's own page and
 * the card on a site's acknowledgement — so what the approver signs, what the site
 * reads and what the PDF prints are one layout.
 *
 * Under every rate: what it is made of — "241.49 + 12.07 tax" when the rate includes
 * tax, "+ 12.68 tax = 266.24" when it does not — so nobody has to work it out.
 */
export type SheetInvoice = Omit<Invoice, "can_edit" | "can_submit" | "can_cancel" | "can_act">;

const n = (value: unknown) => Number(value ?? 0);

/** Exp as the bill prints it: 7/2028. */
export const expText = (value?: string | null) => {
  if (!value) return "—";
  const [y, m] = value.split("-");
  return m ? `${Number(m)}/${y}` : value;
};

export function InvoiceSheet({ invoice, numberPreview, compact = false }: {
  invoice: SheetInvoice;
  /** Shown in place of a number not yet drawn ("TR00309 on submit"). */
  numberPreview?: string | null;
  compact?: boolean;
}) {
  const igst = invoice.tax_mode === "IGST";
  const seller = invoice.seller ?? {};
  const buyer = invoice.buyer ?? {};
  const shownSlabs = (invoice.slabs ?? []).filter(
    (slab) => [0, 5, 12, 18, 28].includes(n(slab.rate)) || n(slab.taxable) !== 0);
  const banner = statusBanner(invoice);

  return (
    <article
      className={`overflow-hidden rounded-2xl border border-line bg-content1 text-ink shadow-sm ${compact ? "text-[12px]" : "text-[13px]"}`}
      aria-label={`GST invoice ${invoice.invoice_no ?? ""}`}
    >
      {/* Title band */}
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-gradient-to-r from-brand-050 via-content1 to-content1 px-5 py-3">
        <div>
          <p className="font-display text-lg font-bold tracking-wide text-ink">GST INVOICE</p>
          <p className="text-[11px] uppercase tracking-[0.18em] text-muted">Original / Duplicate / Triplicate</p>
        </div>
        <div className="text-right">
          <p className="font-mono text-lg font-bold text-brand">
            {invoice.invoice_no ?? (numberPreview ? `${numberPreview}` : "Number on submit")}
          </p>
          {!invoice.invoice_no && (
            <p className="text-[11px] text-muted">{numberPreview ? "likely number — drawn on submit" : "drawn when submitted"}</p>
          )}
        </div>
      </header>
      {banner && (
        <div className={`flex items-center gap-2 px-5 py-2 text-xs font-semibold ${banner.tone}`}>
          <banner.icon className="h-4 w-4" aria-hidden /> {banner.text}
        </div>
      )}

      {/* Parties and facts */}
      <section className="grid gap-0 border-b border-line md:grid-cols-[1fr_1fr_0.8fr]">
        <Party title="From" party={seller} />
        <Party title="To" party={buyer} className="md:border-l md:border-line" />
        <dl className="grid grid-cols-[auto_1fr] content-start gap-x-3 gap-y-1 border-t border-line px-5 py-4 md:border-l md:border-t-0">
          <Fact label="Inv No" value={invoice.invoice_no ?? numberPreview ?? "—"} mono />
          <Fact label="Inv Date" value={fmtDate(invoice.invoice_date)} />
          <Fact label="Type" value={invoice.invoice_type} />
          <Fact label="Transport" value={invoice.transport} />
          <Fact label="Vehicle No" value={invoice.vehicle_no} />
          <Fact label="Ack No" value={invoice.ack_no} />
          <Fact label="Issue No" value={invoice.issue_no} mono />
        </dl>
      </section>

      {/* Lines */}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[980px] border-collapse tabular-nums">
          <thead className="bg-content2/70 text-[11px] font-semibold uppercase tracking-wide text-muted">
            <tr>
              <Th rowSpan={2} left>Product Name</Th>
              <Th rowSpan={2}>Pack</Th>
              <Th rowSpan={2}>O.MRP</Th>
              <Th rowSpan={2}>HSNCODE</Th>
              <Th rowSpan={2} left>Batch No</Th>
              <Th rowSpan={2}>Exp</Th>
              <Th rowSpan={2}>Qty</Th>
              <Th rowSpan={2}>Rate</Th>
              <Th rowSpan={2}>Taxable Amt</Th>
              {igst ? <Th colSpan={2}>IGST</Th> : <><Th colSpan={2}>CGST</Th><Th colSpan={2}>SGST</Th></>}
              <Th rowSpan={2}>Total Amt</Th>
            </tr>
            <tr>
              <Th>%</Th><Th>T.Amt</Th>
              {!igst && <><Th>%</Th><Th>T.Amt</Th></>}
            </tr>
          </thead>
          <tbody>
            {invoice.lines.map((ln, index) => (
              <tr key={ln.key ?? ln.id ?? index} className="border-t border-line/70 odd:bg-content1 even:bg-content2/30">
                <td className="px-3 py-2 text-left">
                  <p className="font-semibold text-ink">{ln.item_name}</p>
                  {ln.item_code && <p className="font-mono text-[11px] text-muted">{ln.item_code}</p>}
                </td>
                <Td>{ln.pack ?? "—"}</Td>
                <Td>{ln.mrp ? inr(ln.mrp) : "0.00"}</Td>
                <Td>{ln.hsn_code ?? "—"}</Td>
                <td className="px-3 py-2 text-left font-mono text-[12px]">{ln.batch_no ?? "—"}</td>
                <Td>{expText(ln.expiry_date)}</Td>
                <Td strong>{Number(ln.qty).toLocaleString("en-IN")}</Td>
                <td className="px-3 py-2 text-right">
                  <p className="font-semibold">{inr(ln.rate)}</p>
                  <RateBreakdown inclusive={invoice.rate_includes_tax} base={n(ln.base_rate)}
                                 tax={n(ln.unit_tax)} rate={n(ln.rate)} />
                </td>
                <Td>{inr(ln.taxable_amt)}</Td>
                {igst ? (
                  <><Td muted>{pctText(ln.igst_pct)}</Td><Td>{inr(ln.igst_amt)}</Td></>
                ) : (
                  <>
                    <Td muted>{pctText(ln.cgst_pct)}</Td><Td>{inr(ln.cgst_amt)}</Td>
                    <Td muted>{pctText(ln.sgst_pct)}</Td><Td>{inr(ln.sgst_amt)}</Td>
                  </>
                )}
                <Td strong>{inr(ln.total_amt)}</Td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Footer: slabs | counts | totals */}
      <section className="grid gap-0 border-t border-line lg:grid-cols-[1.15fr_0.85fr_1fr]">
        <div className="px-5 py-4">
          <table className="w-full tabular-nums text-[12px]">
            <thead className="text-[11px] font-semibold uppercase tracking-wide text-muted">
              <tr>
                <th className="pb-1 text-left">Slab</th>
                <th className="pb-1 text-right">Taxable VALUE</th>
                {igst ? <th className="pb-1 text-right">IGST AMT</th>
                  : <><th className="pb-1 text-right">CGST AMT</th><th className="pb-1 text-right">SGST AMT</th></>}
              </tr>
            </thead>
            <tbody>
              {shownSlabs.map((slab) => {
                const live = n(slab.taxable) !== 0;
                return (
                  <tr key={String(slab.rate)} className={live ? "font-semibold text-ink" : "text-muted"}>
                    <td className="py-0.5">{pctText(slab.rate)}%</td>
                    <td className="py-0.5 text-right">{inr(slab.taxable)}</td>
                    {igst ? <td className="py-0.5 text-right">{inr(slab.igst)}</td>
                      : <><td className="py-0.5 text-right">{inr(slab.cgst)}</td><td className="py-0.5 text-right">{inr(slab.sgst)}</td></>}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <dl className="grid grid-cols-[1fr_auto] content-start gap-x-4 gap-y-1 border-t border-line px-5 py-4 text-[12px] lg:border-l lg:border-t-0">
          <dt className="text-muted">No. of Items</dt><dd className="text-right font-semibold">{invoice.item_count}</dd>
          <dt className="text-muted">No. of Units</dt><dd className="text-right font-semibold">{Number(invoice.unit_count).toLocaleString("en-IN")}</dd>
          <dt className="text-muted">(−/+) Adjust</dt><dd className="text-right">{inr(invoice.adjust_amt)}</dd>
          <dt className="text-muted">Rounding</dt><dd className="text-right">{inr(invoice.rounding_amt)}</dd>
          {invoice.note && (
            <p className="col-span-2 mt-2 rounded-lg bg-content2/60 px-3 py-2 text-[12px] text-body">
              <span className="font-semibold">Note:</span> {invoice.note}
            </p>
          )}
        </dl>
        <dl className="grid grid-cols-[1fr_auto] content-start gap-x-4 gap-y-1.5 border-t border-line px-5 py-4 tabular-nums lg:border-l lg:border-t-0">
          <dt className="text-muted">SubTotal</dt><dd className="text-right">{inr(invoice.sub_total)}</dd>
          <dt className="text-muted">Less Disc <span className="text-[11px]">({pctText(invoice.discount_pct)}%)</span></dt>
          <dd className="text-right text-bad">− {inr(invoice.discount_amt)}</dd>
          <dt className="text-muted">GST Amt <span className="text-[11px]">({igst ? "IGST" : "CGST + SGST"})</span></dt>
          <dd className="text-right">{inr(invoice.gst_total)}</dd>
          <dt className="mt-1 border-t border-line pt-2 text-sm font-bold uppercase tracking-wide text-ink">Net Payable</dt>
          <dd className="mt-1 border-t border-line pt-2 text-right font-display text-xl font-bold text-brand">₹ {inr(invoice.net_payable)}</dd>
        </dl>
      </section>

      <section className="flex flex-wrap items-end justify-between gap-4 border-t border-line bg-content2/40 px-5 py-4">
        <div className="min-w-0">
          <p className="text-[13px] font-semibold text-ink">{invoice.amount_in_words}</p>
          <p className="mt-1 text-[12px] text-muted">IRN NO : {invoice.irn_no || "—"}</p>
        </div>
        <div className="text-right text-[12px]">
          <p className="text-muted">For</p>
          <p className="font-semibold text-ink">{seller.name || "—"}</p>
          {invoice.approved_by_name && (
            <p className="mt-1 inline-flex items-center gap-1 text-ok">
              <BadgeCheck className="h-3.5 w-3.5" aria-hidden /> Approved by {invoice.approved_by_name}
              {invoice.approved_at ? ` · ${fmtDate(invoice.approved_at)}` : ""}
            </p>
          )}
        </div>
      </section>
    </article>
  );
}

function statusBanner(invoice: SheetInvoice) {
  switch (invoice.status) {
    case "PENDING_APPROVAL":
      return { icon: Clock3, tone: "bg-warn-bg text-warn",
        text: `Awaiting approval${invoice.current_approver_name ? ` — with ${invoice.current_approver_name}` : ""}` };
    case "RETURNED":
      return { icon: FileWarning, tone: "bg-warn-bg text-warn",
        text: `Returned for correction${invoice.decision_note ? ` — ${invoice.decision_note}` : ""}` };
    case "REJECTED":
      return { icon: FileWarning, tone: "bg-bad-bg text-bad",
        text: `Rejected${invoice.decision_note ? ` — ${invoice.decision_note}` : ""}` };
    case "CANCELLED":
      return { icon: FileWarning, tone: "bg-bad-bg text-bad",
        text: invoice.decision_note || "Cancelled" };
    case "DRAFT":
      return { icon: Clock3, tone: "bg-content2 text-muted", text: "Draft — not submitted yet" };
    default:
      return null;
  }
}

/** "241.49 + 12.07 tax" under an inclusive rate; "+ 12.68 tax = 266.24" otherwise. */
export function RateBreakdown({ inclusive, base, tax, rate }: {
  inclusive: boolean; base: number; tax: number; rate: number;
}) {
  if (!rate) return null;
  return inclusive ? (
    <p className="whitespace-nowrap text-[11px] text-muted" title="Rate without tax + tax on one unit">
      {inr(base)} <span className="text-muted/80">+</span> {inr(tax)} tax
    </p>
  ) : (
    <p className="whitespace-nowrap text-[11px] text-muted" title="Tax on one unit, and the rate with tax">
      + {inr(tax)} tax = {inr(base + tax)}
    </p>
  );
}

function Party({ title, party, className = "" }: {
  title: string; party: SheetInvoice["seller"]; className?: string;
}) {
  return (
    <div className={`space-y-1 px-5 py-4 ${className}`}>
      <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-muted">{title}</p>
      <p className="text-[15px] font-bold leading-snug text-ink">{party.name || "—"}</p>
      {party.address && <p className="whitespace-pre-line text-[12px] leading-relaxed text-body">{party.address}</p>}
      <div className="flex flex-wrap gap-x-4 gap-y-0.5 pt-1 text-[12px] text-body">
        {party.phone && <span><span className="text-muted">Ph No:</span> {party.phone}</span>}
        {party.dl_no && <span><span className="text-muted">DL No:</span> {party.dl_no}</span>}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-0.5 text-[12px]">
        <span><span className="text-muted">GSTIN:</span> <span className="font-mono font-semibold">{party.gstin || "—"}</span></span>
        <span><span className="text-muted">PAN No:</span> <span className="font-mono">{party.pan || "—"}</span></span>
      </div>
    </div>
  );
}

function Fact({ label, value, mono = false }: { label: string; value?: string | null; mono?: boolean }) {
  return (
    <>
      <dt className="text-[12px] text-muted">{label}</dt>
      <dd className={`text-[12px] font-semibold text-ink ${mono ? "font-mono" : ""}`}>: {value || "—"}</dd>
    </>
  );
}

function Th({ children, rowSpan, colSpan, left = false }: {
  children: React.ReactNode; rowSpan?: number; colSpan?: number; left?: boolean;
}) {
  return (
    <th rowSpan={rowSpan} colSpan={colSpan}
        className={`border-b border-line px-3 py-2 ${left ? "text-left" : "text-center"}`}>
      {children}
    </th>
  );
}

function Td({ children, strong = false, muted = false }: {
  children: React.ReactNode; strong?: boolean; muted?: boolean;
}) {
  return (
    <td className={`px-3 py-2 text-right ${strong ? "font-semibold text-ink" : muted ? "text-muted" : "text-body"}`}>
      {children}
    </td>
  );
}
