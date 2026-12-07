import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Chip } from "@heroui/react";
import { Button, type Column } from "@/shared/components";
import { DocumentList } from "../components/DocumentList";
import { listInwardCorrections } from "../api";
import { fmtQty } from "../format";
import type { InwardCorrectionRow } from "../types";

/**
 * Inward corrections: take stock back off an inward that booked in more than was there
 * (2026-12-02).
 *
 * Posted inwards, OLDEST FIRST — the order the stock came in — each with what its lines
 * still have in the warehouse. "Stock" here is only what is still on the shelf: goods that
 * were issued or moved have left, so a line can give back at most what the warehouse still
 * holds of it, and a whole inward can be cancelled only while all of it is still there.
 *
 * Neither button changes anything here. Each opens the ordinary stock audit pre-filled for
 * the inward, where the count and any codes are confirmed and an approver signs. When it
 * is signed the stock comes off, the inward's received quantity falls to match, and the
 * purchase order is owed the difference again.
 */

const NEW_AUDIT = "/inventory/adjustments/new";

function LinesCell({ row }: { row: InwardCorrectionRow }) {
  const shown = row.lines.filter((l) => l.accepted_qty > 0 || l.corrected_qty > 0);
  return (
    <div className="min-w-0 space-y-1">
      {shown.slice(0, 3).map((l) => (
        <div key={l.line_id} className="flex items-baseline justify-between gap-3 text-xs">
          <span className="min-w-0 truncate" title={l.item_name ?? ""}>
            <span className="font-mono text-[11px] text-muted">{l.item_code}</span>{" "}
            <span className="text-ink">{l.item_name}</span>
          </span>
          <span className="tabular shrink-0 text-muted">
            booked <b className="text-ink">{fmtQty(l.accepted_qty)}</b>
            {" · "}can give back{" "}
            <b className={l.adjustable_qty > 0 ? "text-ink" : "text-warn"}>{fmtQty(l.adjustable_qty)}</b>
            {l.uom_code ? ` ${l.uom_code}` : ""}
          </span>
        </div>
      ))}
      {shown.length > 3 && <div className="text-[11px] text-muted">+{shown.length - 3} more lines</div>}
      {row.lines.some((l) => l.pending_qty > 0) && (
        <Chip size="sm" variant="flat" color="warning">A correction is waiting for approval</Chip>
      )}
    </div>
  );
}

export default function InwardCorrections() {
  const nav = useNavigate();
  const [hasStock, setHasStock] = useState(true);

  const open = (row: InwardCorrectionRow, mode: "adjust" | "cancel") =>
    nav(`${NEW_AUDIT}?inward=${row.receipt_id}&mode=${mode}`);

  const actions = (row: InwardCorrectionRow) => (
    <div className="flex flex-wrap items-center justify-end gap-1.5">
      <Button variant="ghost" disabled={row.adjustable_total <= 0}
              title={row.adjustable_total <= 0 ? "Nothing of this inward is left in the warehouse." : "Reduce the quantity"}
              onClick={() => open(row, "adjust")}>
        Adjust
      </Button>
      <Button variant="ghost" className="text-bad" disabled={!row.can_cancel}
              title={row.cancel_blocked_reason ?? "Take the whole inward back off the shelf"}
              onClick={() => open(row, "cancel")}>
        Cancel inward
      </Button>
    </div>
  );

  const columns: Column<InwardCorrectionRow>[] = [
    {
      key: "grn", header: "Inward",
      render: (r) => (
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold text-ink">{r.grn_no}</div>
          <div className="truncate text-[11px] text-muted">{r.grn_date} · {r.warehouse_name}</div>
        </div>
      ),
    },
    {
      key: "vendor", header: "Vendor · PO", hideOnNarrow: true,
      render: (r) => (
        <div className="min-w-0">
          <div className="truncate text-sm text-ink">{r.vendor_name ?? "—"}</div>
          <div className="truncate text-[11px] text-muted">
            {[r.po_no ? `PO ${r.po_no}` : null, r.invoice_no ? `Inv ${r.invoice_no}` : null].filter(Boolean).join(" · ") || "No PO"}
          </div>
        </div>
      ),
    },
    { key: "lines", header: "Lines", render: (r) => <LinesCell row={r} /> },
    { key: "actions", header: "", render: actions },
  ];

  return (
    <DocumentList<InwardCorrectionRow>
      eyebrow="Warehouse"
      title="Inward corrections"
      queryKey="inward-corrections"
      fetch={(params) => listInwardCorrections({ ...params, has_stock: hasStock })}
      extraParams={{ has_stock: hasStock }}
      columns={columns}
      keyOf={(r) => r.receipt_id}
      searchPlaceholder="Search inward, PO, vendor, invoice or item…"
      empty={hasStock
        ? "No inward has stock left to correct. Show inwards that are fully issued to see them."
        : "No posted inwards."}
      renderCard={(r) => (
        <div className="space-y-2">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="truncate text-sm font-semibold text-ink">{r.grn_no}</div>
              <div className="truncate text-[11px] text-muted">{r.grn_date} · {r.vendor_name ?? "—"}</div>
            </div>
          </div>
          <LinesCell row={r} />
          {actions(r)}
        </div>
      )}
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
        <span>
          Oldest inward first. <b className="text-ink">Can give back</b> is what is still in the
          warehouse from that line; goods already issued or moved are not included.
        </span>
        <label className="inline-flex cursor-pointer items-center gap-2 font-medium text-ink">
          <input type="checkbox" checked={hasStock} onChange={(e) => setHasStock(e.target.checked)} />
          Only inwards with stock still in the warehouse
        </label>
      </div>
    </DocumentList>
  );
}
