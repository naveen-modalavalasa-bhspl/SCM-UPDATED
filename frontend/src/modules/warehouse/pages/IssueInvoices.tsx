import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  BadgeCheck, Building2, Clock3, FileDown, FilePlus2, FileSpreadsheet, FileText,
  MapPin, Receipt, RotateCcw, Sparkles,
} from "lucide-react";
import {
  Button, Can, ErrorBanner, FilterBar, FilterDateRange, FilterMenu, KpiTiles, PageHeader,
  ResponsiveList, StatusPill, useToast, type Column, type KpiTileSpec,
} from "@/shared/components";
import { usePageSize } from "@/shared/hooks/usePageSize";
import { fmtDate, fmtQty } from "../format";
import { inr } from "../invoiceMath";
import {
  INVOICE_STATUS_LABEL, invoiceApi, invoiceFileStem, invoiceKeys, saveFile,
  type InvoiceFilter, type InvoiceIssueRow,
} from "../invoiceApi";

/**
 * Warehouse > Invoices — every POSTED material issue, with its invoice.
 *
 * The tiles are the queue: what still needs an invoice, drafts, what is waiting for
 * a signature, what came back, what is done. Filter by project and by destination
 * (both served, so the menus offer exactly what the filter matches). Every row says
 * what to do next in one button: Create invoice, Continue draft, Fix and resubmit,
 * or View — and an approved one downloads as PDF or Excel from the row itself.
 *
 * This page sits BESIDE the issue flow. Outward QC, consignments and dispatch never
 * wait on an invoice.
 */
export default function IssueInvoices() {
  const nav = useNavigate();
  const toast = useToast();
  const [filter, setFilter] = useState<InvoiceFilter>("NOT_RAISED");
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [project, setProject] = useState("");
  const [destination, setDestination] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const [size, setSize] = usePageSize("wh-invoices");

  useEffect(() => {
    const t = setTimeout(() => setDebounced(search.trim()), 300);
    return () => clearTimeout(t);
  }, [search]);
  useEffect(() => setPage(1), [filter, debounced, project, destination, from, to, size]);

  const params = useMemo(() => ({
    page, size,
    invoice_status: filter === "ALL" ? undefined : filter,
    search: debounced || undefined,
    project_id: project || undefined,
    destination: destination || undefined,
    date_from: from || undefined,
    date_to: to || undefined,
  }), [page, size, filter, debounced, project, destination, from, to]);

  const list = useQuery({
    queryKey: invoiceKeys.list(params),
    queryFn: () => invoiceApi.issues(params),
    placeholderData: (previous) => previous,
  });
  const options = useQuery({ queryKey: invoiceKeys.options, queryFn: invoiceApi.options, staleTime: 60_000 });

  const counts = list.data?.counts;
  const tiles: KpiTileSpec[] = [
    tile("NOT_RAISED", "Needs an invoice", Sparkles, "brand", "Posted issues with no invoice yet"),
    tile("DRAFT", "Drafts", FileText, "neutral", "Saved, not submitted"),
    tile("PENDING_APPROVAL", "Awaiting approval", Clock3, "warn", "Submitted, waiting for a signature"),
    tile("RETURNED", "Returned", RotateCcw, "bad", "Sent back to correct"),
    tile("APPROVED", "Approved", BadgeCheck, "ok", "Final — visible on the site's acknowledgement"),
    tile("ALL", "All posted issues", Receipt, "info", "Everything, invoiced or not"),
  ];
  function tile(key: InvoiceFilter, label: string, icon: KpiTileSpec["icon"],
                tone: KpiTileSpec["tone"], hint: string): KpiTileSpec {
    return {
      key, label, icon, tone, hint,
      value: counts?.[key], failed: Boolean(list.error),
      active: filter === key, onPress: () => setFilter(key),
    };
  }

  const download = async (row: InvoiceIssueRow, kind: "pdf" | "excel") => {
    if (!row.invoice) return;
    try {
      const blob = kind === "pdf" ? await invoiceApi.pdf(row.invoice.id) : await invoiceApi.excel(row.invoice.id);
      saveFile(blob, `${invoiceFileStem({ id: row.invoice.id, invoice_no: row.invoice.invoice_no })}.${kind === "pdf" ? "pdf" : "xlsx"}`);
    } catch (error) {
      toast.fromError(error);
    }
  };

  const open = (row: InvoiceIssueRow) =>
    nav(row.invoice ? `/warehouse/invoices/${row.invoice.id}` : `/warehouse/invoices/new?issue=${row.issue_id}`);

  const action = (row: InvoiceIssueRow) => {
    const inv = row.invoice;
    if (!inv || inv.status === "CANCELLED" || inv.status === "REJECTED") {
      return (
        <Can do="issue_invoice.create">
          <Button onClick={() => nav(`/warehouse/invoices/new?issue=${row.issue_id}`)}>
            <FilePlus2 className="h-4 w-4" /> Create invoice
          </Button>
        </Can>
      );
    }
    if (inv.status === "DRAFT") {
      return <Button variant="soft" onClick={() => open(row)}><FileText className="h-4 w-4" /> Continue draft</Button>;
    }
    if (inv.status === "RETURNED") {
      return <Button variant="soft" onClick={() => open(row)}><RotateCcw className="h-4 w-4" /> Fix &amp; resubmit</Button>;
    }
    return (
      <div className="flex items-center gap-1.5">
        <Button variant="subtle" onClick={() => open(row)}>View</Button>
        {inv.status === "APPROVED" && (
          <>
            <IconAction label="Download PDF" onClick={() => download(row, "pdf")}><FileDown className="h-4 w-4" /></IconAction>
            <IconAction label="Download Excel" onClick={() => download(row, "excel")}><FileSpreadsheet className="h-4 w-4" /></IconAction>
          </>
        )}
      </div>
    );
  };

  const columns: Column<InvoiceIssueRow>[] = [
    {
      key: "issue", header: "Issue",
      render: (r) => (
        <div>
          <p className="font-mono text-sm font-semibold text-ink">{r.issue_no}</p>
          <p className="text-xs text-muted">{fmtDate(r.issue_date)}{r.indent_no ? ` · ${r.indent_no}` : ""}</p>
        </div>
      ),
    },
    {
      key: "project", header: "Project", hideOnNarrow: true,
      render: (r) => <span className="text-sm text-body">{r.project_name || "—"}</span>,
    },
    {
      key: "destination", header: "Destination",
      render: (r) => (
        <div className="flex items-start gap-1.5">
          <MapPin className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted" aria-hidden />
          <div>
            <p className="text-sm font-medium text-ink">{r.destination_name || "—"}</p>
            {r.warehouse_name && <p className="text-xs text-muted">from {r.warehouse_name}</p>}
          </div>
        </div>
      ),
    },
    {
      key: "lines", header: "Items", hideOnNarrow: true,
      render: (r) => (
        <span className="text-sm text-body">{r.total_items} item{r.total_items === 1 ? "" : "s"} · {fmtQty(r.total_qty)} units</span>
      ),
    },
    {
      key: "invoice", header: "Invoice",
      render: (r) => <InvoiceCell row={r} />,
    },
    { key: "action", header: "", render: (r) => action(r) },
  ];

  const projectOptions = (options.data?.projects ?? []).map((p) => ({ value: String(p.id), label: p.name }));
  const destinationOptions = (options.data?.destinations ?? []).map((d) => ({
    value: d.name, label: d.name, hint: `${d.count} issue${d.count === 1 ? "" : "s"}`,
  }));
  const activeFilters = [project, destination, from || to, debounced].filter(Boolean).length;

  return (
    <div className="space-y-1">
      <PageHeader title="Invoices" />
      <p className="-mt-3 mb-4 max-w-3xl text-sm text-muted">
        GST invoices for posted material issues, priced off each batch. Creating one never
        holds up outward QC, consignments or dispatch.
      </p>

      <KpiTiles label="Invoice queues" tiles={tiles} className="mb-4" />

      <FilterBar
        search={search}
        onSearch={setSearch}
        searchPlaceholder="Issue, indent or invoice no."
        active={activeFilters}
        onClear={() => { setSearch(""); setProject(""); setDestination(""); setFrom(""); setTo(""); }}
        right={list.data ? <span className="text-xs text-muted">{list.data.total.toLocaleString("en-IN")} issue{list.data.total === 1 ? "" : "s"}</span> : null}
      >
        <FilterMenu label="Project" value={project} onChange={setProject} options={projectOptions}
                    icon={<Building2 className="h-4 w-4" />} />
        <FilterMenu label="Destination" value={destination} onChange={setDestination}
                    options={destinationOptions} icon={<MapPin className="h-4 w-4" />} />
        <FilterDateRange label="Issue date" from={from} to={to} onFrom={setFrom} onTo={setTo} />
      </FilterBar>

      <ErrorBanner error={list.error} />

      <ResponsiveList
        data={list.data?.items ?? []}
        columns={columns}
        keyOf={(r) => r.issue_id}
        loading={list.isLoading}
        onRowClick={open}
        page={page}
        totalPages={Math.max(1, Math.ceil((list.data?.total ?? 0) / size))}
        onPageChange={setPage}
        pageSize={size}
        onPageSizeChange={setSize}
        totalRows={list.data?.total}
        empty={<EmptyQueue filter={filter} />}
        renderCard={(r) => (
          <div className="space-y-2">
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="font-mono text-sm font-semibold text-ink">{r.issue_no}</p>
                <p className="text-xs text-muted">{fmtDate(r.issue_date)} · {r.project_name || "No project"}</p>
              </div>
              <InvoiceCell row={r} />
            </div>
            <p className="flex items-center gap-1.5 text-sm text-body">
              <MapPin className="h-3.5 w-3.5 text-muted" aria-hidden /> {r.destination_name || "—"}
            </p>
            <div onClick={(event) => event.stopPropagation()}>{action(r)}</div>
          </div>
        )}
      />
    </div>
  );
}

function InvoiceCell({ row }: { row: InvoiceIssueRow }) {
  const inv = row.invoice;
  if (!inv) {
    return <span className="inline-flex items-center gap-1.5 rounded-full bg-brand-050 px-2.5 py-1 text-xs font-semibold text-brand">
      <Sparkles className="h-3 w-3" aria-hidden /> Not raised
    </span>;
  }
  return (
    <div className="space-y-0.5">
      <div className="flex items-center gap-2">
        <StatusPill status={inv.status === "RETURNED" ? "QC_FAILED" : inv.status}
                    label={INVOICE_STATUS_LABEL[inv.status]} />
      </div>
      <p className="text-xs text-muted">
        <span className="font-mono">{inv.invoice_no ?? "Draft"}</span>
        {" · "}<span className="font-semibold text-ink">₹ {inr(inv.net_payable)}</span>
        {" · "}{inv.tax_mode === "IGST" ? "IGST" : "CGST+SGST"}
      </p>
      {inv.status === "PENDING_APPROVAL" && inv.current_approver_name && (
        <p className="text-[11px] text-warn">With {inv.current_approver_name}</p>
      )}
    </div>
  );
}

function IconAction({ label, onClick, children }: { label: string; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      onClick={(event) => { event.stopPropagation(); onClick(); }}
      className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-line text-muted transition hover:border-brand/40 hover:bg-brand-050 hover:text-brand"
    >
      {children}
    </button>
  );
}

function EmptyQueue({ filter }: { filter: InvoiceFilter }) {
  const text: Record<InvoiceFilter, string> = {
    NOT_RAISED: "Every posted issue here has an invoice. Nice and tidy.",
    DRAFT: "No drafts waiting.",
    PENDING_APPROVAL: "Nothing is waiting for approval.",
    RETURNED: "Nothing has been sent back.",
    APPROVED: "No approved invoices yet.",
    ALL: "No posted issues match these filters.",
  };
  return (
    <div className="flex flex-col items-center gap-2 py-10 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-brand-050 text-brand">
        <Receipt className="h-6 w-6" aria-hidden />
      </span>
      <p className="text-sm font-medium text-ink">{text[filter]}</p>
      <p className="text-xs text-muted">An issue appears here once its stock is posted.</p>
    </div>
  );
}
