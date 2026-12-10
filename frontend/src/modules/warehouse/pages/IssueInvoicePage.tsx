import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Skeleton, Switch } from "@heroui/react";
import {
  AlertTriangle, ArrowRight, BadgeCheck, Ban, Building2, CheckCircle2, ClipboardList,
  FileDown, FileSpreadsheet, Info, Landmark, MapPin, MapPinned, Package, RotateCcw,
  Save, Truck, Undo2, XCircle,
} from "lucide-react";
import {
  Button, ErrorBanner, Field, Input, PageHeader, StatusPill, Textarea, useToast,
} from "@/shared/components";
import { useAuth } from "@/shared/auth/AuthContext";
import { fmtDate, today as todayISO } from "../format";
import {
  amountInWords, convertRate, inr, invoiceTotals, looksLikeGstin, money, openingRate,
  panFromGstin, pctText, priceLine, STANDARD_SLABS, type TaxMode,
} from "../invoiceMath";
import {
  INVOICE_STATUS_LABEL, RATE_SOURCE_LABEL, invoiceApi, invoiceFileStem, invoiceKeys, saveFile,
  type Invoice, type InvoiceDraft, type InvoiceParty, type InvoiceWrite, type SourceLine,
} from "../invoiceApi";
import { InvoiceSheet, RateBreakdown, expText, type SheetInvoice } from "../components/InvoiceSheet";
import {
  DecisionDialog, InvoiceReviewDialog, SubmitConfirm, TaxModeDialog,
} from "../components/InvoiceDialogs";

/**
 * One screen for an issue invoice, at two addresses:
 *
 *  - `/warehouse/invoices/new?issue=<id>` — asks how tax is charged first, then opens
 *    the form priced off each line's batch.
 *  - `/warehouse/invoices/<id>` — the form again while it is a draft or was returned
 *    (and the person may price it); otherwise the invoice, read-only, with its
 *    decision buttons and the PDF / Excel downloads.
 *
 * Submitting is confirmed twice: the whole invoice as it will print ("is this
 * correct?"), then the final yes naming the number, the amount and the tax.
 */
export default function IssueInvoicePage() {
  const { id } = useParams();
  const [search] = useSearchParams();
  const issueId = Number(search.get("issue") ?? 0);
  return id ? <ExistingInvoice id={Number(id)} /> : <NewInvoice issueId={issueId} />;
}

// --------------------------------------------------------------------------- //
// New
// --------------------------------------------------------------------------- //

function NewInvoice({ issueId }: { issueId: number }) {
  const nav = useNavigate();
  const draft = useQuery({
    queryKey: invoiceKeys.draft(issueId),
    queryFn: () => invoiceApi.draft(issueId),
    enabled: issueId > 0,
    staleTime: 0,
    gcTime: 0,
  });
  const [mode, setMode] = useState<TaxMode | null>(null);

  // An issue that already has an invoice opens it — never a second one.
  useEffect(() => {
    if (draft.data?.existing_invoice_id) {
      nav(`/warehouse/invoices/${draft.data.existing_invoice_id}`, { replace: true });
    }
  }, [draft.data, nav]);

  if (!issueId) {
    return <Shell><ErrorBanner error={new Error("Open an invoice from Warehouse › Invoices — no issue was named.")} /></Shell>;
  }
  if (draft.error) {
    return <Shell><ErrorBanner error={draft.error} /><BackToList /></Shell>;
  }
  if (draft.isLoading || !draft.data || draft.data.existing_invoice_id) return <FormSkeleton />;

  if (!mode) {
    return (
      <>
        <FormSkeleton dim />
        <TaxModeDialog
          open
          suggested={draft.data.suggestion?.tax_mode ?? "CGST_SGST"}
          reason={draft.data.suggestion?.reason}
          onChoose={setMode}
          onCancel={() => nav("/warehouse/invoices")}
        />
      </>
    );
  }
  return <InvoiceEditor draft={draft.data} initialMode={mode} />;
}

// --------------------------------------------------------------------------- //
// Existing
// --------------------------------------------------------------------------- //

function ExistingInvoice({ id }: { id: number }) {
  const invoice = useQuery({ queryKey: invoiceKeys.one(id), queryFn: () => invoiceApi.get(id) });
  if (invoice.error) return <Shell><ErrorBanner error={invoice.error} /><BackToList /></Shell>;
  if (invoice.isLoading || !invoice.data) return <FormSkeleton />;
  const data = invoice.data;
  if (data.can_edit && (data.status === "DRAFT" || data.status === "RETURNED")) {
    return <InvoiceEditor existing={data} initialMode={data.tax_mode} />;
  }
  return <InvoiceView invoice={data} />;
}

// --------------------------------------------------------------------------- //
// The form
// --------------------------------------------------------------------------- //

interface FormLine {
  source: SourceLine;
  rate: string;
  gst: string;
  mrp: string;
}

const num = (value: string | number | null | undefined) => {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
};

function linesFromDraft(lines: SourceLine[], inclusive: boolean): FormLine[] {
  return lines.map((source) => ({
    source,
    rate: openingRate(num(source.base_rate), num(source.gst_pct), inclusive).toFixed(2),
    gst: pctText(source.gst_pct),
    mrp: source.mrp ? num(source.mrp).toFixed(2) : "",
  }));
}

function linesFromInvoice(invoice: Invoice): FormLine[] {
  const sources = new Map((invoice.source_lines ?? []).map((s) => [s.key, s]));
  return invoice.lines.map((ln) => ({
    source: sources.get(ln.key) ?? { ...ln, issue_item_ids: [], base_rate: num(ln.base_rate) },
    rate: num(ln.rate).toFixed(2),
    gst: pctText(ln.gst_pct),
    mrp: ln.mrp ? num(ln.mrp).toFixed(2) : "",
  }));
}

function InvoiceEditor({ draft, existing, initialMode }: {
  draft?: InvoiceDraft;
  existing?: Invoice;
  initialMode: TaxMode;
}) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const issue = draft?.issue ?? existing?.issue;

  const [mode, setMode] = useState<TaxMode>(initialMode);
  const [inclusive, setInclusive] = useState<boolean>(existing?.rate_includes_tax ?? true);
  const [invoiceDate, setInvoiceDate] = useState(existing?.invoice_date ?? draft?.invoice_date ?? todayISO());
  const [invoiceType, setInvoiceType] = useState(existing?.invoice_type ?? "Credit");
  const [transport, setTransport] = useState(existing?.transport ?? "");
  const [vehicleNo, setVehicleNo] = useState(existing?.vehicle_no ?? draft?.issue?.vehicle_number ?? "");
  const [ackNo, setAckNo] = useState(existing?.ack_no ?? "");
  const [irnNo, setIrnNo] = useState(existing?.irn_no ?? "");
  const [note, setNote] = useState(existing?.note ?? "E.&O.E");
  const [seller, setSeller] = useState<InvoiceParty>(existing?.seller ?? draft?.seller ?? {});
  const [buyer, setBuyer] = useState<InvoiceParty>(existing?.buyer ?? draft?.buyer ?? {});
  const [discount, setDiscount] = useState(existing ? pctText(existing.discount_pct) : "0");
  const [adjust, setAdjust] = useState(existing ? String(num(existing.adjust_amt)) : "0");
  const [roundOff, setRoundOff] = useState(existing?.round_off ?? false);
  const [lines, setLines] = useState<FormLine[]>(() =>
    existing ? linesFromInvoice(existing) : linesFromDraft(draft?.lines ?? [], true));
  const [touched, setTouched] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [dirty, setDirty] = useState(false);

  const mark = <T,>(setter: (v: T) => void) => (value: T) => { setter(value); setDirty(true); };

  // Live figures — the server recomputes the same on save.
  const priced = useMemo(() => lines.map((ln) =>
    priceLine(num(ln.source.qty), num(ln.rate), num(ln.gst), { mode, inclusive })), [lines, mode, inclusive]);
  const totals = useMemo(() => invoiceTotals(priced, {
    mode, discountPct: num(discount), adjust: num(adjust), roundOff,
  }), [priced, mode, discount, adjust, roundOff]);

  const priceless = lines.filter((ln) => num(ln.rate) <= 0);
  const errors = {
    buyer: !buyer.name?.trim() ? "Who is the invoice to?" : null,
    date: !invoiceDate ? "Pick the invoice date" : null,
    discount: num(discount) < 0 || num(discount) > 100 ? "Between 0 and 100" : null,
  };
  const blocking = [
    errors.buyer, errors.date, errors.discount,
    priceless.length ? `${priceless.length} line${priceless.length === 1 ? " has" : "s have"} no rate` : null,
  ].filter(Boolean) as string[];
  const warnings = [
    seller.gstin && !looksLikeGstin(seller.gstin) ? `The seller GSTIN "${seller.gstin}" does not look like a GSTIN.` : null,
    buyer.gstin && !looksLikeGstin(buyer.gstin) ? `The buyer GSTIN "${buyer.gstin}" does not look like a GSTIN.` : null,
    !buyer.gstin ? "The buyer has no GSTIN." : null,
    seller.gstin && buyer.gstin && looksLikeGstin(seller.gstin) && looksLikeGstin(buyer.gstin)
      && (seller.gstin.slice(0, 2) === buyer.gstin.slice(0, 2)) !== (mode === "CGST_SGST")
      ? `The GSTINs say ${seller.gstin.slice(0, 2) === buyer.gstin.slice(0, 2) ? "same state" : "different states"}, but the invoice charges ${mode === "IGST" ? "IGST" : "CGST + SGST"}.`
      : null,
  ].filter(Boolean) as string[];

  const payload = (submit: boolean): InvoiceWrite => ({
    issue_id: existing ? undefined : issue?.id,
    invoice_date: invoiceDate,
    tax_mode: mode,
    rate_includes_tax: inclusive,
    invoice_type: invoiceType,
    round_off: roundOff,
    discount_pct: num(discount),
    adjust_amt: num(adjust),
    seller, buyer,
    transport: transport || null, vehicle_no: vehicleNo || null, ack_no: ackNo || null,
    irn_no: irnNo || null, note: note || null,
    lines: lines.map((ln) => ({
      key: ln.source.key, rate: num(ln.rate), gst_pct: num(ln.gst),
      mrp: ln.mrp === "" ? null : num(ln.mrp),
    })),
    submit,
  });

  const save = useMutation({
    mutationFn: (submit: boolean) => existing
      ? invoiceApi.update(existing.id, payload(submit))
      : invoiceApi.create(payload(submit)),
    onSuccess: (saved, submit) => {
      qc.invalidateQueries({ queryKey: invoiceKeys.all });
      qc.setQueryData(invoiceKeys.one(saved.id), saved);
      setDirty(false);
      setConfirming(false);
      toast.success(submit
        ? { title: `Invoice ${saved.invoice_no} submitted`, message: saved.status === "APPROVED" ? "Approved by its chain at once." : `Waiting for ${saved.current_approver_name ?? "approval"}.` }
        : { title: "Draft saved", message: `NET PAYABLE ₹ ${inr(saved.net_payable)}` });
      nav(`/warehouse/invoices/${saved.id}`, { replace: true });
    },
  });

  const cancel = useMutation({
    mutationFn: (remarks: string) => invoiceApi.cancel(existing!.id, remarks),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: invoiceKeys.all });
      toast.success("Invoice cancelled");
      nav("/warehouse/invoices");
    },
  });

  // Leaving with unsaved prices asks first.
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const setLine = (index: number, patch: Partial<FormLine>) => {
    setLines((current) => current.map((ln, i) => (i === index ? { ...ln, ...patch } : ln)));
    setDirty(true);
  };

  const flipInclusive = (next: boolean) => {
    setLines((current) => current.map((ln) => ({
      ...ln, rate: convertRate(num(ln.rate), num(ln.gst), next).toFixed(2),
    })));
    setInclusive(next);
    setDirty(true);
  };

  const preview: SheetInvoice = useMemo(() => ({
    id: existing?.id ?? 0,
    invoice_no: existing?.invoice_no ?? null,
    invoice_date: invoiceDate,
    status: existing?.status ?? "DRAFT",
    issue_id: issue?.id ?? 0,
    issue_no: issue?.issue_no,
    tax_mode: mode, rate_includes_tax: inclusive, invoice_type: invoiceType, round_off: roundOff,
    seller, buyer, transport, vehicle_no: vehicleNo, ack_no: ackNo, irn_no: irnNo, note,
    discount_pct: num(discount), adjust_amt: totals.adjust, rounding_amt: totals.rounding,
    sub_total: totals.subTotal, discount_amt: totals.discount, taxable_total: totals.taxableTotal,
    gst_total: totals.gstTotal, net_payable: totals.netPayable,
    amount_in_words: amountInWords(totals.netPayable),
    item_count: totals.itemCount, unit_count: totals.unitCount, slabs: totals.slabs,
    lines: lines.map((ln, i) => ({
      ...ln.source, id: i, line_no: i + 1, rate: num(ln.rate), gst_pct: num(ln.gst),
      mrp: ln.mrp === "" ? null : num(ln.mrp), base_rate: priced[i].baseRate,
      unit_tax: priced[i].unitTax, taxable_amt: priced[i].taxable,
      cgst_pct: priced[i].cgstPct, cgst_amt: priced[i].cgst, sgst_pct: priced[i].sgstPct,
      sgst_amt: priced[i].sgst, igst_pct: priced[i].igstPct, igst_amt: priced[i].igst,
      total_amt: priced[i].total,
    })),
  }), [existing, invoiceDate, issue, mode, inclusive, invoiceType, roundOff, seller, buyer, transport,
      vehicleNo, ackNo, irnNo, note, discount, totals, lines, priced]);

  const startReview = () => {
    setTouched(true);
    if (blocking.length) {
      toast.warning({ title: "A few things to finish first", message: blocking.join(" · ") });
      return;
    }
    setReviewing(true);
  };

  const numberPreview = existing?.invoice_no ?? draft?.next_number ?? null;

  return (
    <div>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-3">
            {existing ? (existing.invoice_no ?? "Invoice draft") : "New invoice"}
            {existing && <StatusPill status={existing.status === "RETURNED" ? "QC_FAILED" : existing.status}
                                     label={INVOICE_STATUS_LABEL[existing.status]} />}
          </span>
        }
        back={{ to: "/warehouse/invoices", label: "Back to Invoices" }}
        actions={existing?.can_cancel ? (
          <Button variant="dangerSoft" onClick={() => setCancelling(true)}><Ban className="h-4 w-4" /> Cancel invoice</Button>
        ) : undefined}
      />

      {existing?.status === "RETURNED" && existing.decision_note && (
        <div className="mb-4 flex items-start gap-3 rounded-2xl border border-warn/30 bg-warn-bg px-4 py-3 text-sm text-warn">
          <Undo2 className="mt-0.5 h-5 w-5 shrink-0" aria-hidden />
          <div>
            <p className="font-semibold">Returned for correction</p>
            <p className="text-body">{existing.decision_note}</p>
          </div>
        </div>
      )}

      {issue && <IssueStrip issue={issue} />}

      <ErrorBanner error={save.error} />

      {/* Tax */}
      <section className="mb-4 grid gap-3 rounded-2xl border border-line bg-content1 p-4 shadow-sm md:grid-cols-[auto_1fr]">
        <div>
          <p className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted">Tax type</p>
          <div role="radiogroup" aria-label="Tax type" className="inline-flex rounded-xl border border-line bg-content2 p-1">
            {(["CGST_SGST", "IGST"] as TaxMode[]).map((option) => (
              <button
                key={option}
                type="button"
                role="radio"
                aria-checked={mode === option}
                onClick={() => { setMode(option); setDirty(true); }}
                className={`inline-flex min-h-10 items-center gap-2 rounded-lg px-4 text-sm font-semibold transition ${
                  mode === option ? "bg-content1 text-brand shadow-sm" : "text-muted hover:text-body"
                }`}
              >
                {option === "IGST" ? <MapPinned className="h-4 w-4" /> : <Landmark className="h-4 w-4" />}
                {option === "IGST" ? "IGST" : "CGST + SGST"}
              </button>
            ))}
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="flex items-start gap-2 text-[13px] text-body">
            <Info className="mt-0.5 h-4 w-4 shrink-0 text-brand" aria-hidden />
            {mode === "IGST"
              ? "Different state: each line's GST is charged whole as IGST (5% → 5% IGST)."
              : "Same state: each line's GST is split half and half (5% → 2.5% CGST + 2.5% SGST)."}
            {draft?.suggestion && <span className="text-muted"> Suggested: {draft.suggestion.reason}.</span>}
          </p>
          <label className="flex items-center gap-3 rounded-xl border border-line px-3 py-2">
            <Switch size="sm" isSelected={inclusive} onValueChange={flipInclusive} aria-label="Rate includes tax" />
            <span className="text-sm">
              <span className="font-semibold text-ink">Rate includes tax</span>
              <span className="block text-xs text-muted">
                {inclusive ? "Rate = without-tax rate + tax (as on the paper bill)" : "Tax is added on top of the rate"}
              </span>
            </span>
          </label>
        </div>
      </section>

      {/* Header and parties */}
      <section className="mb-4 grid gap-4 xl:grid-cols-[1fr_1fr_0.9fr]">
        <PartyCard title="From (seller)" icon={<Building2 className="h-4 w-4" />} party={seller}
                   onChange={mark(setSeller)} />
        <PartyCard title="To (buyer)" icon={<MapPin className="h-4 w-4" />} party={buyer}
                   onChange={mark(setBuyer)} required error={touched ? errors.buyer : null} />
        <Panel title="Invoice details" icon={<ClipboardList className="h-4 w-4" />}>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-1 2xl:grid-cols-2">
            <Field label="Inv No" hint="Drawn when the invoice is submitted">
              <div className="flex min-h-11 items-center rounded-xl border border-dashed border-line bg-content2/50 px-3 font-mono text-sm font-semibold text-brand">
                {numberPreview ?? "On submit"}
              </div>
            </Field>
            <Field label="Inv Date" required error={touched ? errors.date : null}>
              <Input type="date" value={invoiceDate} max={todayISO()}
                     onChange={(e) => { setInvoiceDate(e.target.value); setDirty(true); }} />
            </Field>
            <Field label="Type">
              <div className="inline-flex rounded-xl border border-line bg-content2 p-1">
                {["Credit", "Cash"].map((option) => (
                  <button key={option} type="button" onClick={() => { setInvoiceType(option); setDirty(true); }}
                          className={`min-h-9 rounded-lg px-4 text-sm font-semibold ${invoiceType === option ? "bg-content1 text-brand shadow-sm" : "text-muted"}`}>
                    {option}
                  </button>
                ))}
              </div>
            </Field>
            <Field label="Transport">
              <Input value={transport} placeholder="Carrier / own vehicle" onChange={(e) => { setTransport(e.target.value); setDirty(true); }} />
            </Field>
            <Field label="Vehicle No">
              <Input value={vehicleNo} placeholder="AP39 UH 4792" onChange={(e) => { setVehicleNo(e.target.value.toUpperCase()); setDirty(true); }} />
            </Field>
            <Field label="Ack No">
              <Input value={ackNo} onChange={(e) => { setAckNo(e.target.value); setDirty(true); }} />
            </Field>
          </div>
        </Panel>
      </section>

      {/* Lines */}
      <section className="mb-4 overflow-hidden rounded-2xl border border-line bg-content1 shadow-sm">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
          <h2 className="flex items-center gap-2 text-sm font-bold text-ink">
            <Package className="h-4 w-4 text-brand" aria-hidden /> Lines <span className="font-normal text-muted">· priced off each batch</span>
          </h2>
          <p className="text-xs text-muted">Rate, GST % and O.MRP can be changed. Product, batch and quantity come from the issue.</p>
        </header>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[1100px] tabular-nums">
            <thead className="bg-content2/70 text-[11px] font-semibold uppercase tracking-wide text-muted">
              <tr>
                <th className="px-3 py-2 text-left">Product Name</th>
                <th className="px-3 py-2 text-left">Pack · HSNCODE</th>
                <th className="px-3 py-2 text-left">Batch No · Exp</th>
                <th className="px-3 py-2 text-right">Qty</th>
                <th className="px-3 py-2 text-right">O.MRP</th>
                <th className="px-3 py-2 text-right">Rate</th>
                <th className="px-3 py-2 text-right">GST %</th>
                <th className="px-3 py-2 text-right">Taxable Amt</th>
                <th className="px-3 py-2 text-right">{mode === "IGST" ? "IGST T.Amt" : "CGST + SGST T.Amt"}</th>
                <th className="px-3 py-2 text-right">Total Amt</th>
              </tr>
            </thead>
            <tbody>
              {lines.map((ln, index) => {
                const p = priced[index];
                const opening = openingRate(num(ln.source.base_rate), num(ln.gst), inclusive);
                const edited = money(num(ln.rate)) !== opening;
                const missing = num(ln.rate) <= 0;
                const sourceKey = edited ? "EDITED" : ln.source.rate_source;
                return (
                  <tr key={ln.source.key} className={`border-t border-line/70 align-top ${missing && touched ? "bg-bad-bg/40" : ""}`}>
                    <td className="px-3 py-2.5">
                      <p className="font-semibold text-ink">{ln.source.item_name}</p>
                      <p className="font-mono text-[11px] text-muted">{ln.source.item_code}</p>
                    </td>
                    <td className="px-3 py-2.5 text-[12px]">
                      <p className="text-body">{ln.source.pack || "—"}</p>
                      <p className="font-mono text-muted">{ln.source.hsn_code || "No HSN"}</p>
                    </td>
                    <td className="px-3 py-2.5 text-[12px]">
                      <p className="font-mono text-body">{ln.source.batch_no || "—"}</p>
                      <p className="text-muted">Exp {expText(ln.source.expiry_date)}</p>
                    </td>
                    <td className="px-3 py-2.5 text-right font-semibold text-ink">{Number(ln.source.qty).toLocaleString("en-IN")}</td>
                    <td className="w-[110px] px-2 py-2">
                      <NumberCell value={ln.mrp} placeholder="0.00" label={`O.MRP of ${ln.source.item_name}`}
                                  onChange={(value) => setLine(index, { mrp: value })} />
                    </td>
                    <td className="w-[170px] px-2 py-2">
                      <NumberCell value={ln.rate} invalid={missing && touched} label={`Rate of ${ln.source.item_name}`}
                                  onChange={(value) => setLine(index, { rate: value })} />
                      <div className="mt-1 flex items-center justify-end gap-1.5">
                        <RateBreakdown inclusive={inclusive} base={p.baseRate} tax={p.unitTax} rate={p.rate} />
                      </div>
                      <div className="mt-0.5 flex items-center justify-end gap-1">
                        <span title={RATE_SOURCE_LABEL[sourceKey]}
                              className={`rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${
                                sourceKey === "BATCH" ? "bg-ok-bg text-ok"
                                  : sourceKey === "EDITED" ? "bg-info-bg text-info"
                                  : sourceKey === "NONE" ? "bg-bad-bg text-bad" : "bg-warn-bg text-warn"}`}>
                          {sourceKey === "BATCH" ? "Batch rate" : sourceKey === "EDITED" ? "Edited"
                            : sourceKey === "NONE" ? "No price" : sourceKey === "ITEM_PRICE" ? "Item price" : "Issue rate"}
                        </span>
                        {edited && opening > 0 && (
                          <button type="button" title={`Back to ${inr(opening)}`}
                                  onClick={() => setLine(index, { rate: opening.toFixed(2) })}
                                  className="inline-flex h-6 w-6 items-center justify-center rounded-md text-muted hover:bg-content2 hover:text-brand">
                            <RotateCcw className="h-3.5 w-3.5" aria-label="Reset to the batch rate" />
                          </button>
                        )}
                      </div>
                    </td>
                    <td className="w-[96px] px-2 py-2">
                      <GstCell value={ln.gst} onChange={(value) => setLine(index, { gst: value })}
                               label={`GST % of ${ln.source.item_name}`} />
                      <p className="mt-1 text-right text-[10px] text-muted">
                        {mode === "IGST" ? `IGST ${pctText(p.igstPct)}%` : `${pctText(p.cgstPct)} + ${pctText(p.sgstPct)}%`}
                      </p>
                    </td>
                    <td className="px-3 py-2.5 text-right text-body">{inr(p.taxable)}</td>
                    <td className="px-3 py-2.5 text-right text-[12px] text-body">
                      {mode === "IGST" ? inr(p.igst) : (
                        <>
                          <p>{inr(p.cgst)} <span className="text-muted">C</span></p>
                          <p>{inr(p.sgst)} <span className="text-muted">S</span></p>
                        </>
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-right font-semibold text-ink">{inr(p.total)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* Footer */}
      <section className="grid gap-4 lg:grid-cols-[1.1fr_1fr]">
        <Panel title="Tax summary" icon={<Landmark className="h-4 w-4" />}>
          <table className="w-full tabular-nums text-sm">
            <thead className="text-[11px] font-semibold uppercase tracking-wide text-muted">
              <tr>
                <th className="pb-1.5 text-left">Slab</th>
                <th className="pb-1.5 text-right">Taxable VALUE</th>
                {mode === "IGST" ? <th className="pb-1.5 text-right">IGST AMT</th>
                  : <><th className="pb-1.5 text-right">CGST AMT</th><th className="pb-1.5 text-right">SGST AMT</th></>}
              </tr>
            </thead>
            <tbody>
              {totals.slabs.filter((s) => STANDARD_SLABS.includes(s.rate) || s.taxable).map((slab) => (
                <tr key={slab.rate} className={slab.taxable ? "font-semibold text-ink" : "text-muted"}>
                  <td className="py-0.5">{pctText(slab.rate)}%</td>
                  <td className="py-0.5 text-right">{inr(slab.taxable)}</td>
                  {mode === "IGST" ? <td className="py-0.5 text-right">{inr(slab.igst)}</td>
                    : <><td className="py-0.5 text-right">{inr(slab.cgst)}</td><td className="py-0.5 text-right">{inr(slab.sgst)}</td></>}
                </tr>
              ))}
            </tbody>
          </table>
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <Field label="Note">
              <Textarea value={note} minRows={2} maxLength={500}
                        onChange={(e) => { setNote((e.target as HTMLInputElement).value); setDirty(true); }} />
            </Field>
            <Field label="IRN NO" hint="E-invoice reference, when there is one">
              <Input value={irnNo} onChange={(e) => { setIrnNo(e.target.value); setDirty(true); }} />
            </Field>
          </div>
        </Panel>

        <Panel title="Totals" icon={<BadgeCheck className="h-4 w-4" />}>
          <dl className="grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-2 tabular-nums text-sm">
            <dt className="text-muted">No. of Items · Units</dt>
            <dd className="text-right font-semibold">{totals.itemCount} · {totals.unitCount.toLocaleString("en-IN")}</dd>
            <dt className="text-muted">SubTotal</dt><dd className="text-right">{inr(totals.subTotal)}</dd>
            <dt className="flex items-center gap-2 text-muted">
              Less Disc
              <span className="w-[88px]"><NumberCell value={discount} label="Discount %" suffix="%" invalid={!!errors.discount}
                                                     onChange={(v) => { setDiscount(v); setDirty(true); }} /></span>
            </dt>
            <dd className="text-right text-bad">− {inr(totals.discount)}</dd>
            <dt className="text-muted">GST Amt <span className="text-xs">({mode === "IGST" ? "IGST" : "CGST + SGST"})</span></dt>
            <dd className="text-right">{inr(totals.gstTotal)}</dd>
            <dt className="flex items-center gap-2 text-muted">
              (−/+) Adjust
              <span className="w-[110px]"><NumberCell value={adjust} label="Adjustment" allowNegative
                                                      onChange={(v) => { setAdjust(v); setDirty(true); }} /></span>
            </dt>
            <dd className="text-right">{inr(totals.adjust)}</dd>
            <dt className="flex items-center gap-2 text-muted">
              Rounding
              <Switch size="sm" isSelected={roundOff} onValueChange={(v) => { setRoundOff(v); setDirty(true); }}
                      aria-label="Round to the nearest rupee" />
              <span className="text-xs">to the rupee</span>
            </dt>
            <dd className="text-right">{inr(totals.rounding)}</dd>
          </dl>
          <div className="mt-4 rounded-2xl bg-gradient-to-br from-brand-050 to-content2/60 px-4 py-3">
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-xs font-bold uppercase tracking-[0.16em] text-muted">Net Payable</span>
              <span className="font-display text-3xl font-bold text-brand">₹ {inr(totals.netPayable)}</span>
            </div>
            <p className="mt-1 text-[13px] font-medium text-body">{amountInWords(totals.netPayable)}</p>
          </div>
        </Panel>
      </section>

      {/* Sticky action bar */}
      <div className="sticky bottom-0 z-30 -mx-1 mt-5 rounded-2xl border border-line bg-content1/95 px-4 py-3 shadow-[0_-8px_24px_-12px_rgba(0,0,0,0.25)] backdrop-blur">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-4 text-sm">
            <span className="text-muted">NET PAYABLE</span>
            <span className="font-display text-xl font-bold text-brand">₹ {inr(totals.netPayable)}</span>
            <span className="hidden text-muted sm:inline">{totals.itemCount} items · {mode === "IGST" ? "IGST" : "CGST + SGST"}</span>
            {dirty && <span className="hidden rounded-full bg-warn-bg px-2 py-0.5 text-xs font-semibold text-warn md:inline">Unsaved changes</span>}
          </div>
          <div className="flex gap-2">
            <Button variant="subtle" disabled={save.isPending} onClick={() => { setTouched(true); if (!errors.buyer && !errors.date) save.mutate(false); }}>
              <Save className="h-4 w-4" /> {save.isPending && !confirming ? "Saving…" : "Save draft"}
            </Button>
            <Button disabled={save.isPending} onClick={startReview}>
              Review &amp; submit <ArrowRight className="h-4 w-4" />
            </Button>
          </div>
        </div>
      </div>

      <InvoiceReviewDialog
        open={reviewing}
        invoice={preview}
        numberPreview={numberPreview}
        warnings={warnings}
        onEdit={() => setReviewing(false)}
        onConfirm={() => { setReviewing(false); setConfirming(true); }}
      />
      <SubmitConfirm
        open={confirming}
        number={numberPreview}
        amount={totals.netPayable}
        mode={mode}
        busy={save.isPending}
        error={save.error}
        onConfirm={() => save.mutate(true)}
        onClose={() => setConfirming(false)}
      />
      <DecisionDialog
        action={cancelling ? "cancel" : null}
        busy={cancel.isPending}
        error={cancel.error}
        onConfirm={(remarks) => cancel.mutate(remarks)}
        onClose={() => setCancelling(false)}
      />
    </div>
  );
}

// --------------------------------------------------------------------------- //
// Read-only
// --------------------------------------------------------------------------- //

function InvoiceView({ invoice }: { invoice: Invoice }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { can } = useAuth();
  const [action, setAction] = useState<"approve" | "return" | "reject" | null>(null);
  const [copy, setCopy] = useState("ORIGINAL");

  const decide = useMutation({
    mutationFn: ({ kind, remarks }: { kind: "approve" | "return" | "reject"; remarks: string }) =>
      invoiceApi.decide(invoice.id, kind, remarks || undefined),
    onSuccess: (saved) => {
      qc.setQueryData(invoiceKeys.one(saved.id), saved);
      qc.invalidateQueries({ queryKey: invoiceKeys.all });
      setAction(null);
      toast.success({
        title: `Invoice ${saved.invoice_no} ${INVOICE_STATUS_LABEL[saved.status].toLowerCase()}`,
        message: saved.status === "PENDING_APPROVAL" ? `Now with ${saved.current_approver_name ?? "the next approver"}.` : undefined,
      });
    },
  });

  const download = async (kind: "pdf" | "excel") => {
    try {
      const blob = kind === "pdf" ? await invoiceApi.pdf(invoice.id, copy) : await invoiceApi.excel(invoice.id);
      saveFile(blob, `${invoiceFileStem(invoice)}${kind === "pdf" && copy !== "ORIGINAL" ? `-${copy.toLowerCase()}` : ""}.${kind === "pdf" ? "pdf" : "xlsx"}`);
    } catch (error) {
      toast.fromError(error);
    }
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-3">
            {invoice.invoice_no ?? "Invoice draft"}
            <StatusPill status={invoice.status === "RETURNED" ? "QC_FAILED" : invoice.status}
                        label={INVOICE_STATUS_LABEL[invoice.status]} />
          </span>
        }
        back={{ to: "/warehouse/invoices", label: "Back to Invoices" }}
        actions={
          <>
            <select
              aria-label="Copy to print"
              value={copy}
              onChange={(e) => setCopy(e.target.value)}
              className="min-h-11 rounded-xl border border-line bg-content1 px-3 text-sm text-body"
            >
              <option value="ORIGINAL">Original</option>
              <option value="DUPLICATE">Duplicate</option>
              <option value="TRIPLICATE">Triplicate</option>
              <option value="ALL">All three copies</option>
            </select>
            <Button variant="subtle" onClick={() => download("pdf")}><FileDown className="h-4 w-4" /> PDF</Button>
            <Button variant="subtle" onClick={() => download("excel")}><FileSpreadsheet className="h-4 w-4" /> Excel</Button>
            {invoice.can_act && can("issue_invoice.approve") && (
              <>
                <Button variant="dangerSoft" onClick={() => setAction("reject")}><XCircle className="h-4 w-4" /> Reject</Button>
                <Button variant="soft" onClick={() => setAction("return")}><Undo2 className="h-4 w-4" /> Return</Button>
                <Button onClick={() => setAction("approve")}><CheckCircle2 className="h-4 w-4" /> Approve</Button>
              </>
            )}
          </>
        }
      />

      {invoice.issue && <IssueStrip issue={invoice.issue} />}

      {invoice.status === "APPROVED" && (
        <div className="flex items-center gap-3 rounded-2xl border border-ok/30 bg-ok-bg px-4 py-3 text-sm text-ok">
          <BadgeCheck className="h-5 w-5" aria-hidden />
          <span>
            Final and read-only. The receiving site sees it on its acknowledgement
            (for logins allowed to view invoices).
          </span>
        </div>
      )}
      {invoice.status === "PENDING_APPROVAL" && invoice.can_act && (
        <div className="flex items-center gap-3 rounded-2xl border border-warn/30 bg-warn-bg px-4 py-3 text-sm text-warn">
          <AlertTriangle className="h-5 w-5" aria-hidden />
          <span>This invoice is waiting on you. Check the prices and tax, then approve, return or reject.</span>
        </div>
      )}

      <InvoiceSheet invoice={invoice} />

      <p className="text-xs text-muted">
        Prepared by {invoice.created_by_name ?? "—"}{invoice.created_at ? ` on ${fmtDate(invoice.created_at)}` : ""}
        {invoice.submitted_at ? ` · submitted ${fmtDate(invoice.submitted_at)}` : ""}
      </p>

      <DecisionDialog
        action={action}
        number={invoice.invoice_no}
        busy={decide.isPending}
        error={decide.error}
        onConfirm={(remarks) => action && decide.mutate({ kind: action, remarks })}
        onClose={() => setAction(null)}
      />
    </div>
  );
}

// --------------------------------------------------------------------------- //
// Pieces
// --------------------------------------------------------------------------- //

function IssueStrip({ issue }: { issue: NonNullable<InvoiceDraft["issue"]> }) {
  const facts: [string, ReactNode][] = [
    ["Issue", <span className="font-mono">{issue.issue_no}</span>],
    ["Issued", fmtDate(issue.issue_date)],
    ["Indent", issue.indent_no ?? "—"],
    ["Project", issue.project_name ?? "—"],
    ["From", issue.warehouse_name ?? "—"],
    ["Destination", issue.destination_name ?? "—"],
  ];
  return (
    <div className="mb-4 flex flex-wrap items-stretch gap-2">
      {facts.map(([label, value]) => (
        <div key={label} className="min-w-[120px] flex-1 rounded-xl border border-line bg-content1 px-3 py-2">
          <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-muted">{label}</p>
          <p className="truncate text-sm font-semibold text-ink">{value}</p>
        </div>
      ))}
      <div className="flex min-w-[120px] items-center gap-2 rounded-xl border border-line bg-content1 px-3 py-2 text-xs text-muted">
        <Truck className="h-4 w-4" aria-hidden />
        QC and dispatch carry on as normal — an invoice never holds them.
      </div>
    </div>
  );
}

function PartyCard({ title, icon, party, onChange, required = false, error }: {
  title: string; icon: ReactNode; party: InvoiceParty; onChange: (next: InvoiceParty) => void;
  required?: boolean; error?: string | null;
}) {
  const set = (key: keyof InvoiceParty) => (value: string) => {
    const next = { ...party, [key]: value };
    if (key === "gstin") {
      const pan = panFromGstin(value);
      if (pan && (!party.pan || party.pan === panFromGstin(party.gstin))) next.pan = pan;
    }
    onChange(next);
  };
  const gstinOk = !party.gstin || looksLikeGstin(party.gstin);
  return (
    <Panel title={title} icon={icon}>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="sm:col-span-2">
          <Field label="Name" required={required} error={error}>
            <Input value={party.name ?? ""} onChange={(e) => set("name")(e.target.value)} />
          </Field>
        </div>
        <div className="sm:col-span-2">
          <Field label="Address">
            <Textarea value={party.address ?? ""} minRows={2}
                      onChange={(e) => set("address")((e.target as HTMLInputElement).value)} />
          </Field>
        </div>
        <Field label="Phone No">
          <Input value={party.phone ?? ""} inputMode="tel" onChange={(e) => set("phone")(e.target.value)} />
        </Field>
        <Field label="DL No" hint="Drug licence numbers">
          <Input value={party.dl_no ?? ""} onChange={(e) => set("dl_no")(e.target.value)} />
        </Field>
        <Field label="GSTIN" error={gstinOk ? null : "Does not look like a GSTIN (15 characters)"}>
          <Input value={party.gstin ?? ""} maxLength={15} className="font-mono uppercase"
                 onChange={(e) => set("gstin")(e.target.value.toUpperCase())} />
        </Field>
        <Field label="PAN No" hint={party.gstin && panFromGstin(party.gstin) === party.pan ? "Read from the GSTIN" : undefined}>
          <Input value={party.pan ?? ""} maxLength={10} className="font-mono uppercase"
                 onChange={(e) => set("pan")(e.target.value.toUpperCase())} />
        </Field>
      </div>
    </Panel>
  );
}

function Panel({ title, icon, children }: { title: string; icon: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-2xl border border-line bg-content1 p-4 shadow-sm">
      <h2 className="mb-3 flex items-center gap-2 text-sm font-bold text-ink">
        <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand-050 text-brand">{icon}</span>
        {title}
      </h2>
      {children}
    </section>
  );
}

function NumberCell({ value, onChange, label, placeholder, invalid = false, suffix, allowNegative = false }: {
  value: string; onChange: (value: string) => void; label: string; placeholder?: string;
  invalid?: boolean; suffix?: string; allowNegative?: boolean;
}) {
  return (
    <div className={`flex min-h-10 items-center rounded-lg border bg-content1 px-2 focus-within:ring-2 focus-within:ring-brand/30 ${invalid ? "border-bad" : "border-line"}`}>
      <input
        aria-label={label}
        inputMode="decimal"
        value={value}
        placeholder={placeholder}
        onFocus={(e) => e.target.select()}
        onChange={(e) => {
          const next = e.target.value.replace(allowNegative ? /[^0-9.-]/g : /[^0-9.]/g, "");
          if (/^-?\d*\.?\d*$/.test(next)) onChange(next);
        }}
        className="w-full bg-transparent text-right text-sm font-semibold text-ink outline-none"
      />
      {suffix && <span className="pl-1 text-xs text-muted">{suffix}</span>}
    </div>
  );
}

function GstCell({ value, onChange, label }: { value: string; onChange: (value: string) => void; label: string }) {
  const standard = STANDARD_SLABS.map(String);
  return (
    <div className="flex min-h-10 items-center rounded-lg border border-line bg-content1 focus-within:ring-2 focus-within:ring-brand/30">
      <select
        aria-label={label}
        value={standard.includes(value) ? value : "custom"}
        onChange={(e) => onChange(e.target.value === "custom" ? value : e.target.value)}
        className="h-10 w-full cursor-pointer rounded-lg bg-transparent px-2 text-right text-sm font-semibold text-ink outline-none"
      >
        {standard.map((rate) => <option key={rate} value={rate}>{rate}%</option>)}
        {!standard.includes(value) && <option value="custom">{value}%</option>}
      </select>
    </div>
  );
}

function Shell({ children }: { children: ReactNode }) {
  return <div className="space-y-4"><PageHeader title="Invoice" back={{ to: "/warehouse/invoices", label: "Back to Invoices" }} />{children}</div>;
}

function BackToList() {
  const nav = useNavigate();
  return <Button variant="subtle" onClick={() => nav("/warehouse/invoices")}>Back to Invoices</Button>;
}

function FormSkeleton({ dim = false }: { dim?: boolean }) {
  return (
    <div className={`space-y-4 ${dim ? "opacity-40" : ""}`} aria-busy="true" aria-label="Loading the invoice">
      <Skeleton className="h-9 w-64 rounded-lg" />
      <div className="flex gap-2">{Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-14 flex-1 rounded-xl" />)}</div>
      <Skeleton className="h-20 w-full rounded-2xl" />
      <div className="grid gap-4 xl:grid-cols-3">{Array.from({ length: 3 }).map((_, i) => <Skeleton key={i} className="h-64 rounded-2xl" />)}</div>
      <div className="space-y-2 rounded-2xl border border-line p-4">
        {Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-11 w-full rounded-lg" />)}
      </div>
    </div>
  );
}
