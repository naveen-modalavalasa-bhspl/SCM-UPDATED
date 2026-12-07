import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Button, Card, Field, Input, PageHeader, ResponsiveList, Select, Textarea, errorMessage,
  useToast, type Column,
} from "@/shared/components";
import { fmtDate } from "@/shared/datetime";
import { consumptionApi } from "../api";
import {
  blocker, lineKey, overStock, takenRows, toInput, toNumber, todayISO, totalQty, type Picked,
} from "../rules";
import type { EntryType, StockLine } from "../types";

const SIZE = 20;

const variantText = (r: StockLine) =>
  [r.brand_name, r.variant_name, r.model_name].filter(Boolean).join(" · ");

/**
 * Consumption › Record. The shelves of the point(s) this login holds, with a quantity box
 * beside every row. Saving takes the quantity off the shelf at once; a wrong entry is
 * reversed from its own page, not edited. Seen here is only what is free to take: stock a
 * project holds, or another document has reserved, is not offered.
 */
export default function RecordConsumptionPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();

  const [type, setType] = useState<EntryType>("CONSUMPTION");
  const [warehouseId, setWarehouseId] = useState<number | null>(null);
  const [date, setDate] = useState(todayISO());
  const [reason, setReason] = useState("");
  const [remarks, setRemarks] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [picked, setPicked] = useState<Record<string, Picked>>({});
  const [revision, setRevision] = useState(0);

  const meta = useQuery({ queryKey: ["consumption", "meta"], queryFn: consumptionApi.meta });
  const points = useQuery({ queryKey: ["consumption", "points"], queryFn: consumptionApi.points });

  // One point is the common case (a storekeeper holds one LIP): no question to answer.
  useEffect(() => {
    if (warehouseId == null && points.data?.length === 1) setWarehouseId(points.data[0].id);
  }, [points.data, warehouseId]);
  useEffect(() => { setPage(1); }, [search, warehouseId]);

  const stock = useQuery({
    queryKey: ["consumption", "stock", warehouseId, search, page],
    queryFn: () => consumptionApi.stock({
      page, size: SIZE, search: search || undefined, warehouse_id: warehouseId ?? undefined,
    }),
    enabled: warehouseId != null,
  });

  const setQty = (row: StockLine, qty: string) => {
    const key = lineKey(row);
    setPicked((prev) => ({ ...prev, [key]: { row, qty } }));
    setRevision((n) => n + 1);
  };
  const clear = (key: string) => {
    setPicked((prev) => { const next = { ...prev }; delete next[key]; return next; });
    setRevision((n) => n + 1);
  };
  const changePoint = (id: number | null) => {
    // Rows picked at one point mean nothing at another.
    setWarehouseId(id); setPicked({}); setRevision((n) => n + 1);
  };

  const today = todayISO();
  const stop = blocker({ picked, type, reason, warehouseId, today, date });
  const taken = takenRows(picked);

  const save = useMutation({
    mutationFn: () => consumptionApi.create(toInput({
      picked, type, reason, warehouseId: warehouseId!, date, remarks })),
    onSuccess: (entry) => {
      void qc.invalidateQueries({ queryKey: ["consumption"] });
      toast.success(`${entry.consumption_no} recorded — ${toNumber(entry.total_qty)} off the shelf`);
      navigate(`/consumption/${entry.id}`);
    },
  });

  const columns: Column<StockLine>[] = useMemo(() => [
    { key: "item", header: "Item", render: (r) => (
      <div>
        <div className="font-semibold text-ink">{r.item_name}</div>
        <div className="text-xs text-muted">{r.item_code}{variantText(r) ? ` · ${variantText(r)}` : ""}</div>
      </div>) },
    { key: "batch", header: "Batch", hideOnNarrow: true, render: (r) => (
      <div className="text-sm">
        <div>{r.batch_no ?? "—"}</div>
        {r.expiry_date && <div className="text-xs text-muted">exp {fmtDate(r.expiry_date)}</div>}
      </div>) },
    { key: "bin", header: "Location", hideOnNarrow: true, render: (r) => r.bin_code ?? "—" },
    { key: "have", header: "You hold", render: (r) => (
      <span className="tabular-nums">{toNumber(r.available_qty)} {r.uom_code ?? ""}</span>) },
    { key: "qty", header: "Quantity", render: (r) => {
      if (!r.recordable) return <span className="text-xs text-amber-700">{r.blocked_reason}</span>;
      const p = picked[lineKey(r)];
      const bad = p ? overStock(p) : false;
      return (
        <div className="w-32">
          <Input type="number" min="0" step="any" value={p?.qty ?? ""} aria-label={`Quantity of ${r.item_name}`}
            onChange={(e) => setQty(r, e.target.value)} />
          {bad && <div className="mt-1 text-xs font-semibold text-red-600">More than you hold</div>}
        </div>);
    } },
  // eslint-disable-next-line react-hooks/exhaustive-deps
  ], [picked]);

  const totalPages = Math.max(1, Math.ceil((stock.data?.total ?? 0) / SIZE));

  return (
    <div className="space-y-4">
      <PageHeader title="Record consumption" />

      <Card>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="What happened" required>
            <Select value={type} onChange={(v) => { setType((v as EntryType) || "CONSUMPTION"); setReason(""); }}
              options={(meta.data?.entry_types ?? []).map((t) => ({ value: t.value, label: t.label }))} />
          </Field>
          <Field label="Point" required
            hint={points.data && points.data.length === 0 ? "You do not hold a stocking point." : undefined}>
            <Select value={warehouseId ?? ""} placeholder="Choose a point"
              onChange={(v) => changePoint(v ? Number(v) : null)}
              options={(points.data ?? []).map((p) => ({ value: p.id, label: p.name ?? `Point ${p.id}` }))} />
          </Field>
          <Field label="Date of use" required>
            <Input type="date" value={date} max={today} onChange={(e) => setDate(e.target.value)} />
          </Field>
          {type === "WASTAGE" && (
            <Field label="Reason" required>
              <Select value={reason} placeholder="Why was it wasted?" onChange={(v) => setReason(v ?? "")}
                options={(meta.data?.wastage_reasons ?? []).map((r) => ({ value: r.value, label: r.label }))} />
            </Field>
          )}
        </div>
        <div className="mt-3">
          <Field label="Remarks">
            <Textarea value={remarks} maxLength={2000}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setRemarks(e.target.value)} />
          </Field>
        </div>
      </Card>

      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold text-ink">Stock you hold</h2>
        <input value={search} onChange={(e) => setSearch(e.target.value)}
          placeholder="Search item, code or batch"
          className="ml-auto h-11 w-full rounded-xl border border-line bg-content1 px-3 text-sm sm:w-72" />
      </div>
      {stock.error != null && <p className="text-sm font-semibold text-red-600">{errorMessage(stock.error)}</p>}
      <ResponsiveList<StockLine>
        editable revision={revision}
        data={stock.data?.items ?? []} columns={columns} keyOf={lineKey}
        loading={stock.isLoading && warehouseId != null}
        page={page} totalPages={totalPages} onPageChange={setPage}
        empty={warehouseId == null ? "Choose a point to see what you hold."
          : "Nothing free to record at this point. Reserved or project-held stock is not offered."}
        renderCard={(r) => (
          <div className="space-y-2">
            <div className="font-semibold text-ink">{r.item_name}</div>
            <div className="text-xs text-muted">{r.item_code}{r.batch_no ? ` · batch ${r.batch_no}` : ""}
              {r.expiry_date ? ` · exp ${fmtDate(r.expiry_date)}` : ""}</div>
            <div className="text-sm">You hold <span className="font-semibold tabular-nums">{toNumber(r.available_qty)} {r.uom_code ?? ""}</span></div>
            {r.recordable ? (
              <>
                <Input type="number" min="0" step="any" value={picked[lineKey(r)]?.qty ?? ""}
                  aria-label={`Quantity of ${r.item_name}`} onChange={(e) => setQty(r, e.target.value)} />
                {picked[lineKey(r)] && overStock(picked[lineKey(r)]) &&
                  <div className="text-xs font-semibold text-red-600">More than you hold</div>}
              </>
            ) : <div className="text-xs text-amber-700">{r.blocked_reason}</div>}
          </div>)} />

      <Card>
        <h2 className="mb-2 text-base font-semibold text-ink">This entry</h2>
        {taken.length === 0 ? (
          <p className="text-sm text-muted">Nothing yet. Type a quantity beside an item above.</p>
        ) : (
          <ul className="divide-y divide-line">
            {taken.map((p) => (
              <li key={lineKey(p.row)} className="flex items-center justify-between gap-3 py-2 text-sm">
                <span className="min-w-0 truncate text-ink">{p.row.item_name}
                  {p.row.batch_no ? <span className="text-muted"> · batch {p.row.batch_no}</span> : null}</span>
                <span className="flex shrink-0 items-center gap-3">
                  <span className="font-semibold tabular-nums">{toNumber(p.qty)} {p.row.uom_code ?? ""}</span>
                  <button type="button" className="min-h-11 px-2 text-xs font-semibold text-red-600"
                    onClick={() => clear(lineKey(p.row))}>Remove</button>
                </span>
              </li>
            ))}
          </ul>
        )}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
          <div className="text-sm text-body">
            {taken.length} item{taken.length === 1 ? "" : "s"} · total <span className="font-semibold tabular-nums">{totalQty(picked)}</span>
          </div>
          <div className="flex items-center gap-3">
            {stop && taken.length > 0 && <span className="text-sm text-amber-700">{stop}</span>}
            <Button disabled={stop != null || save.isPending} onClick={() => save.mutate()}>
              {save.isPending ? "Saving…" : type === "WASTAGE" ? "Record wastage" : "Record consumption"}
            </Button>
          </div>
        </div>
        {save.error != null && <p className="mt-2 text-sm font-semibold text-red-600">{errorMessage(save.error)}</p>}
      </Card>
    </div>
  );
}
