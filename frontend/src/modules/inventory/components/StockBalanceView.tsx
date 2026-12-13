import { useState } from "react";
import { PackQty, usePackSummary } from "@/shared/packing";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Chip } from "@heroui/react";
import { Boxes, Layers, TriangleAlert, CalendarClock, Tag as TagIcon, Download, MapPin, ScanLine, Truck, X, ChevronDown } from "lucide-react";

/** REQ_032 — the outward pipeline, served per item per point (`service.stock_pipeline`). */
const PIPELINE = [
  ["issued_pending_qty", "Issued, not sent", "text-warn"],
  ["outgoing_qty", "Going out", "text-brand"],
  ["incoming_qty", "Incoming", "text-ok"],
] as const;
import {
  Button, Card, KpiTiles, PageHeader, ResponsiveGrid, ResponsiveList,
  type Column, type KpiTileSpec,
} from "@/shared/components";
import { FilterBar, FilterSelect, FilterToggle, FilterSelect as FilterMenu,
} from "./FilterBar";
import { DetailSheet, SheetRow, SheetSection } from "./DetailSheet";
import { UnitCell, UnitsPanel } from "./UnitsPanel";
import {
  getSerialSummary, getStockBalances, getStockDetail, getStockGroups, getStockSummary, getWarehouses, getProjects,
  indexSerials, lookupUnit, unplaced,
} from "../api";
import type { StockBalanceItem, StockDetail, StockGroupRow, StockLot } from "../types";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { LotWarrantyCell, lotWarrantySentence } from "./warrantyCell";
import { TONE_BLUE } from "@/shared/components/tones";
import { ItemBrandFilters } from "./ItemBrandFilters";
import { BrandCell, brandWords } from "./BrandCell";

/** Value columns read off stk_balance.valuation_rate / stock_value. Both are 0 across
 *  the live data, so an uncosted row says so rather than printing a confident ₹0.00. */
const money = (n?: number) =>
  !n ? <span className="text-muted">Not costed</span> : `₹${n.toLocaleString("en-IN", { minimumFractionDigits: 2 })}`;

/**
 * An indent sets aside a QUANTITY of an item at a point — never a batch or a location;
 * the batch is chosen FEFO when it is issued. So on a lot the indent's hold is not
 * "reserved": it is shelf stock, and the set-aside is shown once, against the item.
 */
const shelfQty = (r: { available_qty: number }) => r.available_qty;
/** Everything reserved on this lot, an indent's allocation included (2026-10-13): once
 *  an indent is allocated, its quantity shows here as Reserved. */
const otherHeld = (r: { reserved_qty: number }) => Math.max(0, r.reserved_qty);

const qty = (n: number, uom?: string) => `${n.toLocaleString("en-IN")}${uom ? ` ${uom}` : ""}`;

/** What to print for a lot's unit of measure. `uom_code` is the identity every stored
 *  document is keyed on, so it is never renamed; the six oldest masters just happen to
 *  carry their prefix inside it, which read as "12 UOM-GMS". The name says "GMS". */
const uomOf = (r: { uom_name?: string | null; uom_code?: string }) => r.uom_name || r.uom_code;

const daysTo = (d?: string) =>
  d ? Math.ceil((new Date(d).getTime() - Date.now()) / 86_400_000) : null;

function stockState(r: StockBalanceItem) {
  const left = daysTo(r.expiry_date);
  if (r.available_qty <= 0) return { label: "Out of stock", color: "danger" as const };
  if (left !== null && left <= 30) return { label: `Expires in ${left}d`, color: "warning" as const };
  if (r.reorder_level > 0 && r.available_qty < r.reorder_level)
    return { label: "Below reorder", color: "warning" as const };
  return { label: "In stock", color: "success" as const };
}

/** Colored initial tile, so rows scan by shape before they read by name. */
const TILE_TONES = [
  "bg-brand-050 text-brand",
  "bg-ok-bg text-ok",
  "bg-warn-bg text-warn",
  "bg-info-bg text-info",
];
function ItemTile({ name }: { name: string }) {
  const tone = TILE_TONES[(name.charCodeAt(0) || 0) % TILE_TONES.length];
  return (
    <span
      aria-hidden
      className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg font-display text-sm font-bold ${tone}`}
    >
      {(name.charAt(0) || "?").toUpperCase()}
    </span>
  );
}

/** How much of what is on the shelf is free vs spoken for. Render-only picture of
 *  available/(available+reserved); no number here is new. */
function LevelBar({ r }: { r: StockBalanceItem }) {
  const total = shelfQty(r) + otherHeld(r);
  if (total <= 0) return null;
  const freePct = Math.round((r.available_qty / total) * 100);
  return (
    <div className="mt-1 flex h-1.5 w-20 overflow-hidden rounded-full bg-content2" aria-hidden>
      <div className="bg-brand transition-all" style={{ width: `${freePct}%` }} />
      {otherHeld(r) > 0 && <div className="bg-warn" style={{ width: `${100 - freePct}%` }} />}
    </div>
  );
}

/** Expiry as a coloured chip — red gone, amber close, quiet otherwise. */
function ExpiryChip({ date }: { date?: string }) {
  const left = daysTo(date);
  if (!date) return <span className="text-[11px] text-muted">No expiry</span>;
  const color = left !== null && left <= 0 ? "danger" : left !== null && left <= 30 ? "warning" : "default";
  return (
    <Chip size="sm" variant="flat" color={color}>
      {date}
    </Chip>
  );
}

const EXPIRY_WINDOWS = [
  { value: "30", label: "Expiring in next 30 days" },
  { value: "60", label: "Expiring in next 60 days" },
  { value: "90", label: "Expiring in next 90 days" },
  { value: "expired", label: "Already Expired" },
  { value: "expired_30", label: "Expired in last 30 days" },
  { value: "expired_60", label: "Expired in last 60 days" },
  { value: "expired_90", label: "Expired in last 90 days" },
  { value: "custom", label: "Custom Date Range" },
];

/** Warehouse › zone › rack › bin. Wraps rather than scrolls: a deep tree still reads. */
function LocationPath({ path }: { path: (string | undefined)[] }) {
  const parts = path.filter(Boolean) as string[];
  if (!parts.length) return <p className="text-sm text-muted">Location unknown</p>;
  return (
    <div className="flex flex-wrap items-center gap-1 py-1">
      {parts.map((p, i) => (
        <span key={`${p}-${i}`} className="flex items-center gap-1">
          {i > 0 && <span className="text-muted">›</span>}
          <span
            className={
              i === parts.length - 1
                ? "rounded-md bg-brand/10 px-2 py-0.5 text-sm font-semibold text-brand"
                : "text-sm text-body"
            }
          >
            {p}
          </span>
        </span>
      ))}
    </div>
  );
}

/**
 * What indents have set aside of this item here — a QUANTITY each, never a batch. The
 * storekeeper picks the batch FEFO when the issue is made, so whichever indent is
 * issued first gets the earliest-expiring stock.
 */
function SetAside({ detail, loading, uom }: { detail?: StockDetail; loading: boolean; uom?: string }) {
  if (loading) return <p className="text-sm text-muted">Loading…</p>;
  const rows = detail?.set_aside ?? [];
  const total = detail?.set_aside_total ?? 0;
  const free = detail?.total_available ?? 0;
  return (
    <div className="space-y-2.5">
      <div className="grid grid-cols-2 gap-2">
        <div className="rounded-lg border border-warn/30 bg-warn/[0.05] p-3">
          <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">Set aside</div>
          <div className="mt-0.5 font-display text-lg font-bold tabular text-warn">{qty(total, uom)}</div>
        </div>
        <div className="rounded-lg border border-ok/30 bg-ok/[0.05] p-3">
          <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">Free to allocate</div>
          <div className="mt-0.5 font-display text-lg font-bold tabular text-ok">{qty(free, uom)}</div>
        </div>
      </div>
      {rows.length === 0 ? (
        <p className="rounded-lg border border-dashed border-line px-3 py-3 text-center text-xs text-muted">
          No indent has this item set aside here.
        </p>
      ) : (
        <ul className="divide-y divide-line/60 overflow-hidden rounded-lg border border-line/70">
          {rows.map((r) => (
            <li key={r.indent_id} className="flex items-center justify-between gap-3 px-3 py-2.5">
              <div className="min-w-0">
                <Link to={`/indents/${r.indent_id}`}
                      className="font-mono text-xs font-semibold text-ink hover:text-brand hover:underline">
                  {r.indent_no ?? `Indent #${r.indent_id}`}
                </Link>
                <div className="text-[11px] text-muted">
                  {r.since ? `Since ${new Date(r.since).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}` : ""}
                  {r.by_name ? ` · by ${r.by_name}` : ""}
                </div>
              </div>
              <div className="shrink-0 text-right">
                <div className="font-display text-sm font-bold tabular text-warn">{r.quantity.toLocaleString("en-IN")}</div>
                {uom && <div className="text-[10px] text-muted">{uom}</div>}
              </div>
            </li>
          ))}
        </ul>
      )}
      <p className="text-[11px] leading-relaxed text-muted">
        Quantity only — no batch or location is held. The batch is picked earliest-expiry-first when the issue is made.
      </p>
    </div>
  );
}

function LotCard({ lot, uom }: { lot: StockLot; uom?: string }) {
  const left = lot.days_to_expiry;
  return (
    <div className="rounded-lg border border-line/70 p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="font-mono text-xs font-semibold text-ink">{lot.batch_no || "No batch"}</div>
          <div className="text-[11px] text-muted">
            {lot.expiry_date ? `Expires ${lot.expiry_date}` : "No expiry"}
            {lot.project_name ? ` · ${lot.project_name}` : ""}
          </div>
        </div>
        {left !== null && left !== undefined && (
          <Chip size="sm" variant="flat" color={left <= 0 ? "danger" : left <= 30 ? "warning" : "default"}>
            {left <= 0 ? "Expired" : `${left}d left`}
          </Chip>
        )}
      </div>
      <LocationPath path={lot.location_path} />
      <div className="flex gap-4 text-sm">
        <span>Available <strong className="text-ink">{shelfQty(lot).toLocaleString("en-IN")}</strong> {uom}</span>
        {otherHeld(lot) > 0 && <span className="text-warning">Reserved {otherHeld(lot)}</span>}
      </div>
      {lot.asset_code && (
        <div className="mt-1 font-mono text-[11px] text-muted">{lot.asset_code}</div>
      )}
    </div>
  );
}

export function StockBalanceView() {
  const navigate = useNavigate();
  // Seeded from the URL so Stocking Points can hand off "show me what is at THIS
  // point" without the reader re-picking a warehouse out of a thousand-row dropdown.
  // Read once, as the initial value — after that the filter is the user's, and
  // re-syncing it would fight every change they make.
  const [params] = useSearchParams();
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(20);
  const [search, setSearch] = useState("");
  const [warehouseId, setWarehouseId] = useState(params.get("warehouse_id") ?? "");
  // "" = every project, "0" = stock that belongs to no project.
  const [projectId, setProjectId] = useState(params.get("project_id") ?? "");
  // Item and brand (2026-12-13). Seeded from the URL like the point, so a link can open
  // "this item, this brand" straight away. "0" brand = stock with no brand recorded.
  const [itemId, setItemId] = useState(params.get("item_id") ?? "");
  const [brandId, setBrandId] = useState(params.get("brand_id") ?? "");
  const [expiringIn, setExpiringIn] = useState("");
  const [expiryFrom, setExpiryFrom] = useState("");
  const [expiryTo, setExpiryTo] = useState("");
  /* What the grid is showing. Was a single "Include zero / fully reserved" toggle,
     which asked two questions at once and answered neither: "there is none left" and
     "there is some but it is all committed" are different problems with different
     fixes, and the toggle lumped them together with the ordinary rows. */
  const [stockView, setStockView] = useState("");
  const [belowReorder, setBelowReorder] = useState(false);
  const [selected, setSelected] = useState<StockBalanceItem | null>(null);
  /* Reading list vs ledger truth. Lots are the rows stock moves on; the overview
   * is one card per item per point — "what do we have here, what is set aside,
   * and in which batches" — with the reserved face figure that never disappears
   * when a hold moves bays. */
  // Three readings of one shelf (2026-12-13): per item, per item AND brand, per lot.
  // One lot holding two brands is two lot rows, each saying which brand it is.
  const [balanceView, setBalanceView] = useState<"overview" | "brands" | "lots">(
    params.get("view") === "brands" ? "brands" : "overview");
  const grouped = balanceView !== "lots";
  const [expanded, setExpanded] = useState<string | null>(null);

  const { data: warehouses = [] } = useQuery({ queryKey: ["warehouses"], queryFn: getWarehouses });
  const { data: projects = [] } = useQuery({
    queryKey: ["stock-balance", "projects"], queryFn: getProjects, staleTime: 5 * 60_000,
  });

  // Dismissed by hand: after "found it, that one is in BIN-A2" the banner has done its
  // job, and it should not need the search cleared to go away.
  const [hitDismissed, setHitDismissed] = useState(false);

  // Opened only when a row is clicked: the lots and the walk down the location tree
  // are a second query, so the list itself stays one cheap page of stk_balance.
  const { data: detail, isLoading: detailLoading } = useQuery<StockDetail>({
    queryKey: ["stock-detail", selected?.id],
    queryFn: () => getStockDetail(selected!.id),
    enabled: !!selected,
  });

  const debouncedSearch = useDebouncedValue(search);

  // Is the text in the search box the identity of ONE unit? The list search matches
  // item, batch and bin; a serial, an IMEI or an asset code names a single physical
  // thing, and the answer to it is "it is in this bin", not a page of lots. Asked in
  // parallel with the list, so neither waits for the other.
  const { data: unitHit } = useQuery({
    queryKey: ["unit-lookup", debouncedSearch],
    queryFn: () => lookupUnit(debouncedSearch),
    // Six characters and no spaces: a serial, an IMEI and a code are all single
    // tokens, so "face mask" is not worth a lookup.
    enabled: debouncedSearch.trim().length >= 6 && !/\s/.test(debouncedSearch.trim()),
  });

  const listFilters = {
    search: debouncedSearch,
    warehouse_id: warehouseId,
    project_id: projectId,
    item_id: itemId || undefined,
    brand_ids: brandId || undefined,
    expiring_in_days: ["30", "60", "90"].includes(expiringIn) ? Number(expiringIn) : undefined,
    expiry_status: expiringIn === "expired" ? "expired" : undefined,
    expired_in_last_days: expiringIn.startsWith("expired_") ? Number(expiringIn.split("_")[1]) : undefined,
    expiry_from: expiringIn === "custom" ? expiryFrom : undefined,
    expiry_to: expiringIn === "custom" ? expiryTo : undefined,
    stock_view: stockView || undefined,
    below_reorder: belowReorder,
    page,
    size,
  };

  // A serial or an IMEI is not text on any stk_balance column, so searching one left
  // the grid empty under a banner that had just said where the unit was. When the
  // lookup resolves, the LIST is asked for that unit's item at that point instead —
  // "where is this thing" answered by the lot that holds it.
  const filters = unitHit
    ? { ...listFilters, search: "", item_id: unitHit.item_id,
        warehouse_id: unitHit.warehouse_id ?? listFilters.warehouse_id }
    : listFilters;

  const { data, isLoading } = useQuery({
    queryKey: ["stock-balance", filters],
    queryFn: () => getStockBalances(filters),
  });
  const rows = data?.items ?? [];
  const totalPages = data?.total ? Math.ceil(data.total / size) : 0;
  // How each row on the page is bagged — "2 Carton + 3 Box" (2026-10-08).
  const packs = usePackSummary(rows.map((r) => r.id));

  const { data: groupData, isLoading: groupsLoading } = useQuery({
    queryKey: ["stock-balance-groups", balanceView, filters],
    queryFn: () => getStockGroups({ ...filters, by_brand: balanceView === "brands" }),
    enabled: grouped,
  });
  const groupRows: StockGroupRow[] = groupData?.items ?? [];
  const groupPages = groupData?.total ? Math.ceil(groupData.total / size) : 0;

  // The tiles are counted on the server over every matching row. Summing `rows` here
  // summed one page: at 20/page the screen claimed 20 stock lines and 11 items over
  // a 90-row dataset, and the numbers moved whenever the page size changed.
  // `page`/`size` are deliberately left out of the key so paging does not refetch it.
  const { page: _page, size: _size, ...summaryFilters } = filters;
  const { data: summary, isLoading: summaryLoading } = useQuery({
    queryKey: ["stock-summary", summaryFilters],
    queryFn: () => getStockSummary(summaryFilters),
  });
  // `undefined`, not "—", while the count is in flight: the KPI strip draws a skeleton
  // for undefined and an em dash only when the request actually FAILED, and those are
  // different things to tell a reader. 0 stays 0 — a real answer, never a blank.
  const stat = (n?: number) =>
    summaryLoading || n === undefined ? undefined : n.toLocaleString("en-IN");

  // Per-unit identity for the rows on screen. A balance row is a LOT, and its single
  // serial_number column cannot hold the 88 units a lot can contain, so the codes are
  // fetched for the page and merged. Keyed on the page's rows, so paging refetches.
  const { data: serialRows = [] } = useQuery({
    queryKey: ["stock-serials", rows.map((r) => `${r.item_id}:${r.warehouse_id}`).join(",")],
    queryFn: () => getSerialSummary(rows.map((r) => r.item_id),
                                    rows.map((r) => r.warehouse_id)),
    enabled: rows.length > 0,
  });
  const serialsByRow = indexSerials(serialRows);

  /** The serial to show for a lot, or nothing.
   *
   *  FIXED 2026-08-21 — both readers below fell back to `r.serial_number` when the
   *  serial summary had none, and for an UNSERIALISED lot that column holds the asset
   *  or consumable code: `warehouse._place_unit_codes` writes the one string into both,
   *  because `whs_serial_numbers.serial_number` is UNIQUE and NOT NULL. So the code
   *  appeared under "Serial / IMEI" and again in the Codes column beside it, and one
   *  lot read as two identities.
   *
   *  The summary endpoint is already right (`warehouse.serial_summary` keeps a serial
   *  only for a serial-tracked item), so the fallback was the whole bug — it reached
   *  past a deliberately empty list to the raw column. A lot carrying a code is
   *  identified BY that code; it has no serial to show. Same rule as
   *  `StockLedgerView.serialOf`. */
  const serialOf = (r: { serial_number?: string | null; asset_code?: string | null;
                         consumable_code?: string | null }) =>
    (r.asset_code || r.consumable_code) ? undefined : r.serial_number ?? undefined;
  // Narrowest key first: the units in THIS bin and THIS batch. A lot only widens the
  // question to the whole bin, or the whole point, when it does not itself name one —
  // a lot standing in BINA1 that has no units of its own has none, and must not be
  // handed the unplaced ones sitting in bulk. See indexSerials.
  const unitsOf = (r: StockBalanceItem) => {
    const bin = unplaced(r.bin_id), batch = unplaced(r.batch_id);
    return serialsByRow.get(`${r.item_id}:${r.warehouse_id}:${bin}:${batch}`)
      ?? (batch ? undefined : serialsByRow.get(`${r.item_id}:${r.warehouse_id}:${bin}`))
      ?? (bin || batch ? undefined : serialsByRow.get(`${r.item_id}:${r.warehouse_id}`));
  };

  /** Which lot a cell's popover should list the units of. */
  const lotOf = (r: StockBalanceItem) => ({
    itemId: r.item_id,
    warehouseId: r.warehouse_id,
    binId: r.bin_id,
    batchId: r.batch_id,
    itemCode: r.item_code,
    expected: unitsOf(r)?.count,
    label: r.bin_code || r.warehouse_name,
  });

  const activeFilters =
    [search, warehouseId, projectId, itemId, brandId, expiringIn, expiryFrom, expiryTo]
      .filter(Boolean).length +
    (stockView ? 1 : 0) +
    (belowReorder ? 1 : 0);

  const hit = hitDismissed ? null : unitHit;

  const clear = () => {
    setHitDismissed(false);
    setSearch(""); setWarehouseId(""); setProjectId(""); setExpiringIn("");
    setItemId(""); setBrandId("");
    setExpiryFrom(""); setExpiryTo("");
    setStockView(""); setBelowReorder(false);
    setPage(1);
  };

  const exportCsv = () => {
    const header = ["Item Code", "Item Name", "Brand", "Category", "Warehouse", "Bin", "Batch",
                    "Expiry", "Available", "Reserved", "Serials", "IMEIs",
                    "Asset / consumable codes", "Warranty", "Rate", "Value"];
    const cell = (v: any) => {
      if (v == null) return '""';
      const s = String(v).replace(/"/g, '""');
      return `"${s}"`;
    };
    const body = rows.map((r) => [
      r.item_code, r.item_name, brandWords(r), r.category_name, r.warehouse_name, r.bin_code,
      r.batch_number, r.expiry_date,
      shelfQty(r), otherHeld(r),
      // Three columns, because the three identities are not interchangeable. The
      // summary carries the first five of each — the whole list of a single lot is a
      // Download away in the row's popover, which is the right place for 88 codes.
      unitsOf(r)?.serials.join(" | ") || serialOf(r),
      unitsOf(r)?.imeis.join(" | "),
      unitsOf(r)?.codes.join(" | ") || (r.asset_code ?? r.consumable_code),
      lotWarrantySentence(unitsOf(r)?.warranty, unitsOf(r)?.count ?? 0) ?? "",
      r.valuation_rate, r.total_value,
    ]);
    const csv = [header, ...body].map((line) => line.map(cell).join(",")).join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `stock-balance-${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const columns: Column<StockBalanceItem>[] = [
    {
      key: "item",
      header: "Item",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <ItemTile name={r.item_name} />
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink">{r.item_name}</div>
            <div className="font-mono text-[11px] text-muted">
              {r.item_code}{r.category_name ? ` · ${r.category_name}` : ""}
            </div>
          </div>
        </div>
      ),
    },
    {
      // Its own column (2026-12-13): one lot holding two brands is two rows, and
      // without this they were two identical-looking rows of different quantities.
      key: "brand",
      header: "Brand",
      render: (r) => <BrandCell value={r} />,
    },
    {
      key: "location",
      header: "Location",
      render: (r) => (
        <div className="flex min-w-0 items-start gap-1.5">
          <MapPin size={14} className="mt-0.5 shrink-0 text-muted" />
          <div className="min-w-0">
            <div className="truncate text-sm text-body">{r.warehouse_name}</div>
            <div className="text-[11px] text-muted">
              {r.bin_code || "No bin"}{r.project_name ? ` · ${r.project_name}` : ""}
            </div>
          </div>
        </div>
      ),
    },
    {
      key: "batch",
      header: "Batch / Expiry",
      hideOnNarrow: true,
      render: (r) => (
        <div className="flex min-w-0 flex-col items-start gap-1">
          <span className="truncate rounded-md bg-content2/70 px-2 py-0.5 font-mono text-[11px] font-semibold text-body">
            {r.batch_number || "No batch"}
          </span>
          <ExpiryChip date={r.expiry_date} />
        </div>
      ),
    },
    {
      key: "available",
      header: "Available",
      className: "text-right",
      render: (r) => (
        <div className="inline-flex flex-col items-end">
          <span className="font-display text-base font-bold tabular text-ink">{qty(shelfQty(r), uomOf(r))}</span>
          <LevelBar r={r} />
        </div>
      ),
    },
    {
      key: "packing",
      header: "Packing",
      hideOnNarrow: true,
      render: (r) => {
        const row = packs.data?.[r.id];
        if (!row?.packs?.length) return <span className="text-xs text-muted">Loose</span>;
        // The packs (a part pack reads "1 Carton (350/500)"), the balance in the item's
        // own unit under them, and the hierarchy one press away (2026-10-11). A pack
        // under its minimum is flagged by PackQty; the repack is on Stock Segregation >
        // Lots.
        return <PackQty entries={row.packs} qty={r.physical_qty} uom={uomOf(r)} itemId={r.item_id} />;
      },
    },
    {
      key: "reserved",
      header: "Reserved",
      className: "text-right",
      render: (r) => (
        <span className={otherHeld(r) > 0 ? "font-semibold text-warn" : "text-muted"}
              title="Reserved on this lot — an indent's allocation, a return or a project hold">
          {otherHeld(r)}
        </span>
      ),
    },
    // REQ_032. Item-at-point figures, not per lot — every lot row of one item at one
    // point carries the same three, so they are never summed down the column.
    ...PIPELINE.map(([key, header, tone]) => ({
      key,
      header,
      className: "text-right",
      hideOnNarrow: true,
      render: (r: StockBalanceItem) => {
        const v = Number(r[key] ?? 0);
        return <span className={v > 0 ? `font-semibold ${tone}` : "text-muted"}>{v}</span>;
      },
    })),
    {
      // "On Hand" was available + reserved, and reserved stock is precisely what is
      // NOT on hand — it belongs to somebody else's indent. Showing it invited people
      // to allocate against goods that were already spoken for. Available and Reserved
      // are both above; the sum adds nothing but a wrong word. The serial goes here
      // instead, which is what the column is actually wanted for.
      key: "serial",
      header: "Serial / IMEI",
      hideOnNarrow: true,
      render: (r) => {
        const units = unitsOf(r);
        // Serial first, IMEI second: both name the unit, and an item is rarely
        // tracked by both. The lot's own column is the last resort — it holds one
        // value for a lot that may contain eighty units.
        const first = units?.serials[0] ?? units?.imeis[0] ?? serialOf(r);
        return (
          <UnitCell
            text={first}
            extra={units ? units.count - 1 : 0}
            lot={units ? lotOf(r) : undefined}
            title={r.item_name}
          />
        );
      },
    },
    {
      // The warranty each unit brought in on its GRN (MoM point 25): how many of the
      // lot's units have one, and how many end within 30 days or have ended.
      key: "warranty",
      header: "Warranty",
      hideOnNarrow: true,
      render: (r) => {
        const units = unitsOf(r);
        return <LotWarrantyCell warranty={units?.warranty} units={units?.count ?? 0} />;
      },
    },
    {
      key: "unit_code",
      header: "Asset / Consumable code",
      hideOnNarrow: true,
      render: (r) => {
        const units = unitsOf(r);
        const first = units?.codes[0] ?? r.asset_code ?? r.consumable_code;
        return (
          <UnitCell
            text={first}
            extra={units?.codes.length ? units.count - 1 : 0}
            lot={units?.codes.length ? lotOf(r) : undefined}
            title={r.item_name}
          />
        );
      },
    },
    {
      key: "rate",
      header: "Rate",
      className: "text-right",
      hideOnNarrow: true,
      render: (r) => <span className="text-sm">{money(r.valuation_rate)}</span>,
    },
    {
      key: "value",
      header: "Value",
      className: "text-right",
      hideOnNarrow: true,
      render: (r) => <span className="text-sm">{money(r.total_value)}</span>,
    },
    {
      key: "state",
      header: "Status",
      render: (r) => {
        const s = stockState(r);
        return <Chip size="sm" variant="flat" color={s.color}>{s.label}</Chip>;
      },
    },
  ];

  return (
    <div>
      <PageHeader
        eyebrow="Inventory"
        title="Stock Balance"
        actions={
          <>
            {/* Header actions are `ghost` with a 16px icon, app-wide (2026-08-23). The same
                Export button was `primary` on Stock Ledger, `secondary` here and
                `subtle` on Adjustments — three weights for one action, so the eye
                read them as three different levels of importance. Approvals' Export
                is the reference; a solid fill in the header competes with the one
                button on the page that CREATES something. */}
            <Button className={TONE_BLUE} variant="ghost" disabled={rows.length === 0} onClick={exportCsv}>
              <Download className="h-4 w-4" /> Export CSV
            </Button>
            <Button variant="ghost" onClick={() => navigate("/inventory/labels")}>
              <TagIcon className="h-4 w-4" /> Labels & Printing
            </Button>
          </>
        }
      />

      {/* `undefined` while a count is in flight — the strip draws a skeleton for it.
          Rendering 0 0 0 0 read as a real answer ("no stock, nothing expiring") on a
          screen that was still loading.

          The first three are READ-OUTS and say so by taking no `onPress`: "on hand" is
          a quantity, not a set of rows, and narrowing the list to "distinct items"
          means nothing. The last two ARE sets, and each is the filter it counts. A
          tile that cannot filter must not pretend it can — a press that does nothing
          is worse than no press at all. */}
      <KpiTiles label="Stock summary" className="mb-4" tiles={[
        {
          key: "on_hand", label: "On hand", icon: Boxes, tone: "brand",
          // Counted by the same query over the same rows as Stocking Points, and first
          // because it is the number the two screens get read against each other on.
          value: summaryLoading || summary?.total_qty === undefined
            ? undefined
            : summary.total_qty.toLocaleString("en-IN", { maximumFractionDigits: 3 }),
        },
        { key: "lines", label: "Stock lines", value: stat(summary?.stock_lines),
          icon: Layers, tone: "info" },
        { key: "items", label: "Distinct items", value: stat(summary?.distinct_items),
          icon: Boxes, tone: "info" },
        // Hidden, not zeroed, when no item in the master carries a reorder level: a
        // "Below reorder 0" tile reads as "nothing needs ordering" when the truth is
        // that nobody has said what low means yet. Comes back on its own the moment a
        // reorder level is set on any item.
        ...(summary?.reorder_configured === false ? [] : [{
          key: "reorder", label: "Below reorder", value: stat(summary?.below_reorder),
          icon: TriangleAlert, tone: summary?.below_reorder ? "bad" : "neutral",
          active: belowReorder,
          onPress: () => { setBelowReorder((on) => !on); setPage(1); },
        } as KpiTileSpec]),
        // REQ_032 read-outs: what is between shelves, over the points on screen.
        { key: "issued_pending", label: "Issued, not sent", icon: Layers, tone: "warn",
          value: stat(summary?.issued_pending_qty) },
        { key: "outgoing", label: "Going out (in transit)", icon: Truck, tone: "brand",
          value: stat(summary?.outgoing_qty) },
        { key: "incoming", label: "Incoming", icon: Truck, tone: "ok",
          value: stat(summary?.incoming_qty) },
        {
          key: "expiring", label: "Expiring ≤30d", value: stat(summary?.expiring_30_days),
          icon: CalendarClock, tone: summary?.expiring_30_days ? "warn" : "neutral",
          active: expiringIn === "30",
          onPress: () => {
            setExpiringIn((on) => (on === "30" ? "" : "30"));
            setPage(1);
          },
        },
      ] satisfies KpiTileSpec[]} />

      {/* One unit, found by whatever identity is printed on it. This is the answer to
          "where is THIS thing", which a list of lots cannot give. */}
      {hit && (
        <div className="mb-4 rounded-2xl border border-brand/40 bg-brand-050/40 p-4">
          <div className="flex items-start justify-between gap-3">
            <div className="flex min-w-0 items-start gap-3">
              <ScanLine size={18} className="mt-0.5 shrink-0 text-brand" />
              <div className="min-w-0">
                <div className="text-sm font-semibold text-ink">
                  {hit.item_name}
                  <span className="ml-1 font-normal text-muted">{hit.item_code}</span>
                </div>
                <div className="mt-0.5 text-xs text-body">
                  {hit.warehouse_name || "Unknown point"}
                  {hit.bin_code ? ` › ${hit.bin_code}` : " › no bin recorded"}
                  {hit.batch_no ? ` · Batch ${hit.batch_no}` : ""}
                  {hit.expiry_date ? ` · Expires ${hit.expiry_date}` : ""}
                </div>
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {([
                    ["Serial", hit.serial_number],
                    ["IMEI", hit.imei],
                    [hit.is_asset ? "Asset code" : "Consumable code",
                     hit.asset_code || hit.consumable_code],
                  ] as const).filter(([, v]) => v).map(([label, v]) => (
                    <span key={label} className="rounded bg-content1 px-2 py-0.5 text-[11px] text-body">
                      <span className="text-muted">{label} </span>
                      <span className="font-mono">{v}</span>
                    </span>
                  ))}
                  <Chip size="sm" variant="flat">{hit.status}</Chip>
                </div>
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <Button
                variant="secondary"
                onClick={() => {
                  setWarehouseId(String(hit.warehouse_id ?? ""));
                  setPage(1);
                }}
              >
                Show this point
              </Button>
              <button
                type="button"
                aria-label="Dismiss"
                className="rounded-md p-2 text-muted transition-colors hover:bg-content2"
                onClick={() => setHitDismissed(true)}
              >
                <X size={14} />
              </button>
            </div>
          </div>
        </div>
      )}

      <FilterBar
        search={search}
        onSearch={(v) => { setHitDismissed(false); setSearch(v); }}
        searchPlaceholder="Scan or type a serial, IMEI, asset code, item, batch or bin…"
        onClear={clear}
        active={activeFilters}
      >
        <ItemBrandFilters
          itemId={itemId}
          onItem={(v) => { setItemId(v); setPage(1); }}
          brandId={brandId}
          onBrand={(v) => { setBrandId(v); setPage(1); }}
        />
        <FilterSelect
          value={warehouseId}
          onChange={setWarehouseId}
          placeholder="All warehouses"
          options={warehouses.map((w) => ({ value: w.id, label: w.name }))}
        />
        <FilterSelect
          value={projectId}
          onChange={(v) => { setProjectId(v); setPage(1); }}
          placeholder="All projects"
          options={[
            { value: "0", label: "No project (general stock)" },
            ...projects.map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
        <FilterSelect
          value={expiringIn}
          onChange={setExpiringIn}
          placeholder="Any expiry"
          options={EXPIRY_WINDOWS}
        />
        {expiringIn === "custom" && (
          <>
            <input
              type="date"
              value={expiryFrom}
              max={expiryTo || undefined}
              onChange={(e) => setExpiryFrom(e.target.value)}
              aria-label="From expiry date"
              className="h-11 rounded-xl border border-line/60 bg-content1 px-3 text-sm text-ink shadow-sm outline-none focus:border-brand focus:ring-2 focus:ring-brand/25"
            />
            <input
              type="date"
              value={expiryTo}
              min={expiryFrom || undefined}
              onChange={(e) => setExpiryTo(e.target.value)}
              aria-label="To expiry date"
              className="h-11 rounded-xl border border-line/60 bg-content1 px-3 text-sm text-ink shadow-sm outline-none focus:border-brand focus:ring-2 focus:ring-brand/25"
            />
          </>
        )}
        <FilterSelect
          value={size.toString()}
          onChange={(val) => { setSize(Number(val)); setPage(1); }}
          placeholder="20 per page"
          // A page size must always hold a value: the shared pill offers a "Show all"
          // row by default, and picking it here set the size to "" -> Number("") -> 0.
          allowEmpty={false}
          options={[
            { value: "20", label: "20 per page" },
            { value: "50", label: "50 per page" },
            { value: "100", label: "100 per page" },
            { value: "200", label: "200 per page" },
            { value: "500", label: "500 per page" },
          ]}
        />
        {/* Same reason as the tile: with no reorder level anywhere the filter can only
            ever return an empty grid, which reads as "no stock is low". */}
        {summary?.reorder_configured !== false && (
          <FilterToggle active={belowReorder} onChange={setBelowReorder}>Below reorder</FilterToggle>
        )}
        <FilterMenu
          placeholder="Available stock"
          value={stockView}
          onChange={setStockView}
          options={[
            { value: "all", label: "All stock" },
            { value: "zero", label: "Zero stock items" },
            { value: "reserved", label: "Fully reserved" },
          ]}
        />
      </FilterBar>

      {/* Lots move stock; the overview reads it. One row per item per point,
        * batches tucked inside the card, reserved on the face in both places. */}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="flex rounded-full bg-content2 p-1" role="tablist" aria-label="Stock balance view">
          {([
            ["overview", "Item overview"],
            ["brands", "Brand view"],
            ["lots", "Lot detail"],
          ] as const).map(([level, label]) => (
            <button
              key={level}
              role="tab"
              aria-selected={balanceView === level}
              onClick={() => { setBalanceView(level); setPage(1); setExpanded(null); }}
              className={`rounded-full px-4 py-1.5 text-xs font-bold transition-all ${
                balanceView === level
                  ? "bg-content1 text-ink shadow-sm"
                  : "text-muted hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        {balanceView === "overview" && (
          <span className="text-[11px] text-muted">
            One row per item at each point — open a card for its batches. Reserved shows here and inside.
          </span>
        )}
        {balanceView === "brands" && (
          <span className="text-[11px] text-muted">
            One row per item, point and brand. An item's brand rows add up to its overview row.
          </span>
        )}
      </div>

      {grouped ? (
        <div className="space-y-2.5">
          {groupsLoading && (
            <Card className="p-6 text-center text-sm text-muted">Reading the shelves…</Card>
          )}
          {!groupsLoading && groupRows.length === 0 && (
            <Card className="p-6 text-center text-sm text-muted">
              {activeFilters ? "No stock matches these filters." : "No stock on hand. Rows appear once a GRN is received."}
            </Card>
          )}
          {groupRows.map((g) => {
            const key = `${g.warehouse_id}:${g.item_id}:${g.brand_id ?? "all"}:${g.variant_id ?? 0}:${g.model_id ?? 0}`;
            const open = expanded === key;
            const setAside = Math.max(0, (g.indent_held_qty ?? 0));
            const heldByOthers = Math.max(0, g.reserved_qty - setAside);
            const freePct = g.total_qty > 0 ? Math.round((g.available_qty / g.total_qty) * 100) : 0;
            return (
              <Card key={key} className="overflow-hidden p-0">
                <button
                  onClick={() => setExpanded(open ? null : key)}
                  className="flex w-full flex-wrap items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-content2/40"
                  aria-expanded={open}
                >
                  <ItemTile name={g.item_name ?? "?"} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-semibold text-ink">{g.item_name}</span>
                    <span className="block font-mono text-[11px] text-muted">
                      {g.item_code}{g.category_name ? ` · ${g.category_name}` : ""}
                    </span>
                    {balanceView === "brands" && <BrandCell value={g} className="mt-1" />}
                    <span className="mt-0.5 flex items-center gap-1 text-[11px] text-muted">
                      <MapPin size={12} className="shrink-0" />
                      <span className="truncate">{g.warehouse_name}</span>
                      <span>· {g.batches.length} batch{g.batches.length === 1 ? "" : "es"} · {g.lots} lot{g.lots === 1 ? "" : "s"}</span>
                    </span>
                  </span>
                  <span className="text-right">
                    <span className="block font-display text-lg font-bold tabular text-ink">
                      {g.total_qty.toLocaleString("en-IN")}{g.uom_name ? ` ${g.uom_name}` : ""}
                    </span>
                    <span className="block text-[11px] text-muted">
                      Free <b className="tabular text-ok">{g.available_qty.toLocaleString("en-IN")}</b>
                    </span>
                  </span>
                  <span className={`flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-bold ${
                    g.reserved_qty > 0 ? "bg-warn/10 text-warn ring-1 ring-warn/30" : "bg-content2 text-muted"
                  }`} title="Set aside for indents + held by returns / project holds. Same figure inside the card.">
                    Reserved {g.reserved_qty.toLocaleString("en-IN")}
                  </span>
                  <ChevronDown size={16} className={`shrink-0 text-muted transition-transform ${open ? "rotate-180" : ""}`} />
                </button>
                <div className="px-4 pb-1">
                  <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-content2" aria-hidden>
                    <div className="bg-gradient-to-r from-brand to-[#b04a8a] transition-all" style={{ width: `${freePct}%` }} />
                    {heldByOthers > 0 && <div className="bg-warn/70" style={{ width: `${100 - freePct}%` }} />}
                  </div>
                </div>
                {/* More than one brand of this item here: one press to see each,
                    already narrowed to this item at this point. */}
                {balanceView === "overview" && (g.brand_count ?? 0) > 1 && (
                  <div className="px-4 pb-2 pt-1">
                    <button
                      type="button"
                      onClick={() => {
                        setItemId(String(g.item_id)); setWarehouseId(String(g.warehouse_id));
                        setBalanceView("brands"); setPage(1); setExpanded(null);
                      }}
                      className="inline-flex min-h-8 items-center gap-1.5 rounded-full bg-brand-050 px-3 text-[11px] font-semibold text-brand ring-1 ring-brand/20 transition hover:bg-brand/10"
                    >
                      <TagIcon className="h-3 w-3" aria-hidden />
                      {g.brand_count} brands — see each
                    </button>
                  </div>
                )}
                {open && (
                  <div className="space-y-2 border-t border-line/60 bg-content2/30 px-4 py-3">
                    <div className="grid grid-cols-3 gap-2">
                      {([
                        ["On shelf", g.total_qty, "text-ink"],
                        ["Free to give", g.available_qty, "text-ok"],
                        ["Reserved", g.reserved_qty, "text-warn"],
                      ] as const).map(([label, v, tone]) => (
                        <div key={label} className="rounded-xl border border-line/60 bg-content1 px-3 py-2">
                          <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">{label}</div>
                          <div className={`font-display text-base font-bold tabular ${tone}`}>{v.toLocaleString("en-IN")}</div>
                        </div>
                      ))}
                    </div>
                    <p className="text-[11px] leading-relaxed text-muted">
                      Reserved is for the whole of this item at {g.warehouse_name ?? "this point"}
                      {setAside > 0 && <> — <b className="text-ink">{setAside.toLocaleString("en-IN")}</b> of it set aside for indents</>}.
                      It is never tied to a batch: the batch is picked earliest-expiry-first when the issue is made.
                    </p>
                    <div className="space-y-1.5">
                      {g.batches.map((b) => (
                        <div key={b.batch_id} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-line/60 bg-content1 px-3 py-2">
                          <span className="rounded-md bg-content2/70 px-2 py-0.5 font-mono text-[11px] font-semibold text-body">
                            {b.batch_no || "No batch"}
                          </span>
                          <ExpiryChip date={b.expiry_date ?? undefined} />
                          <span className="text-xs text-body">
                            <b className="tabular text-ink">{b.total_qty.toLocaleString("en-IN")}</b> on shelf
                          </span>
                          <span className="ml-auto text-[11px] text-muted">
                            {b.bins} bay{b.bins === 1 ? "" : "s"}
                            {b.bin_codes.length > 0 ? ` · ${b.bin_codes.join(", ")}${b.bins > b.bin_codes.length ? "…" : ""}` : ""}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </Card>
            );
          })}
          {groupPages > 1 && (
            <div className="flex items-center justify-center gap-3 pt-1 text-sm">
              <Button variant="subtle" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
              <span className="text-muted">Page {page} of {groupPages}</span>
              <Button variant="subtle" disabled={page >= groupPages} onClick={() => setPage(page + 1)}>Next</Button>
            </div>
          )}
        </div>
      ) : (
      <Card className="p-2">
        <ResponsiveList
          data={rows}
          columns={columns}
          keyOf={(r) => r.id}
          loading={isLoading}
          onRowClick={(row) => { if (row.id > 0) setSelected(row); }}
          page={page}
          totalPages={totalPages}
          onPageChange={setPage}
          // The serial/code lookup lands after the list. Without this the table keeps
          // the cells it built before that answer arrived — see ResponsiveList.revision.
          revision={`${serialRows.length}:${rows.length}:${Object.keys(packs.data ?? {}).length}`}
          empty={
            activeFilters
              ? "No stock matches these filters."
              : "No stock on hand. Rows appear once a GRN is received."
          }
          renderCard={(r) => {
            const s = stockState(r);
            return (
              <div className="space-y-1.5">
                <div className="flex items-start justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    <ItemTile name={r.item_name} />
                    <span className="truncate font-semibold text-ink">{r.item_name}</span>
                  </div>
                  <Chip size="sm" variant="flat" color={s.color}>{s.label}</Chip>
                </div>
                <div className="font-mono text-[11px] text-muted">{r.item_code}</div>
                <BrandCell value={r} />
                <div className="text-xs text-muted">{r.warehouse_name} · {r.bin_code || "No bin"}</div>
                <div className="text-xs text-muted">
                  Batch {r.batch_number || "—"} · {r.expiry_date ? `Expires ${r.expiry_date}` : "No expiry"}
                </div>
                <div className="flex gap-4 text-sm">
                  <span>Available <strong>{qty(shelfQty(r), uomOf(r))}</strong></span>
                  <span className="text-muted">Reserved {otherHeld(r)}</span>
                </div>
              </div>
            );
          }}
        />
      </Card>
      )}

      <DetailSheet
        open={!!selected}
        onClose={() => setSelected(null)}
        title={selected?.item_name ?? ""}
        subtitle={selected?.item_code}
        badge={
          selected && (
            <Chip size="sm" variant="flat" color={stockState(selected).color}>
              {stockState(selected).label}
            </Chip>
          )
        }
        footer={
          <>
            <Button variant="subtle" onClick={() => setSelected(null)}>Close</Button>
            <Button onClick={() => navigate(`/inventory/ledger?item_id=${selected?.item_id}`)}>
              View movements
            </Button>
          </>
        }
      >
        {selected && (
          <>
            <SheetSection title="Quantities">
              <ResponsiveGrid cols={3} gap="gap-2">
                {([
                  ["Available", shelfQty(selected), "text-brand"],
                  ["Reserved", otherHeld(selected), "text-warning"],
                  // Not "On hand": this is available + reserved, and reserved goods
                  // are committed elsewhere. "Total in stock" says what it is without
                  // implying any of it is free to give.
                  ["Total in stock", selected.physical_qty, "text-ink"],
                ] as const).map(([label, v, tone]) => (
                  <div key={label} className="rounded-lg border border-line/70 p-3">
                    <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">{label}</div>
                    <div className={`text-xl font-bold ${tone}`}>{v.toLocaleString("en-IN")}</div>
                    <div className="text-[10px] text-muted">{uomOf(selected)}</div>
                  </div>
                ))}
              </ResponsiveGrid>
              <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3">
                {PIPELINE.map(([key, label, tone]) => (
                  <div key={key} className="rounded-lg border border-line/70 p-2">
                    <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">{label}</div>
                    <div className={`text-base font-bold ${Number(selected[key] ?? 0) > 0 ? tone : "text-muted"}`}>
                      {Number(selected[key] ?? 0).toLocaleString("en-IN")}
                    </div>
                  </div>
                ))}
              </div>
              <p className="mt-1 text-[11px] text-muted">
                For this item at {selected.warehouse_name || "this point"}, across all its lots.
              </p>
            </SheetSection>

            <SheetSection title="Where it sits">
              <LocationPath path={detail?.location_path ?? [selected.warehouse_name]} />
              <SheetRow label="Project" value={selected.project_name} />
            </SheetSection>

            <SheetSection title="Identity & Tracking">
              <SheetRow label="Category" value={selected.category_name} />
              {/* The barcode IS the item code. A separate barcode_value was optional,
                  usually empty, and when it was filled it named a different string
                  from the one printed on the shelf label — two identities for one
                  item. The code is what Labels & Printing encodes. */}
              <SheetRow label="Barcode (item code)" value={selected.item_code} />
              <SheetRow label="Batch" value={selected.batch_number} />
              <SheetRow label="Expiry" value={selected.expiry_date} />
              <SheetRow label="Bin" value={selected.bin_code} />
            </SheetSection>

            {/* The units themselves — every serial, IMEI and asset/consumable code
                standing in this lot, copyable and downloadable. The list row has space
                for one; "which units are actually here" is the question that follows,
                and the answer has to leave the browser. */}
            <SheetSection title="Units in this lot">
              <UnitsPanel
                itemId={selected.item_id}
                warehouseId={selected.warehouse_id}
                binId={selected.bin_id}
                batchId={selected.batch_id}
                itemCode={selected.item_code}
                expected={unitsOf(selected)?.count}
              />
            </SheetSection>

            <SheetSection title={`Lots in ${selected.warehouse_name || "this warehouse"}`}>
              {detailLoading && <p className="text-sm text-muted">Loading lots…</p>}
              {!detailLoading && !detail?.lots.length && (
                <p className="text-sm text-muted">No lot rows for this item here.</p>
              )}
              <div className="space-y-2">
                {detail?.lots.map((lot) => <LotCard key={lot.id} lot={lot} uom={uomOf(selected)} />)}
              </div>
            </SheetSection>

            <SheetSection title="Set aside for indents">
              <SetAside detail={detail} loading={detailLoading} uom={uomOf(selected)} />
            </SheetSection>

            <SheetSection title="Costing & Planning">
              <SheetRow label="Valuation rate" value={money(selected.valuation_rate)} />
              <SheetRow label="Stock value" value={money(selected.total_value)} />
              <SheetRow
                label="Reorder level"
                value={selected.reorder_level > 0 ? selected.reorder_level : <span className="text-muted">Not set</span>}
              />
              <SheetRow
                label="Last movement"
                value={selected.last_movement_at ? new Date(selected.last_movement_at).toLocaleString() : null}
              />
            </SheetSection>
          </>
        )}
      </DetailSheet>
    </div>
  );
}
