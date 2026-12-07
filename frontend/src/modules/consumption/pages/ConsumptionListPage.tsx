import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Button, Can, PageHeader, ResponsiveList, StatusPill, errorMessage, type Column,
} from "@/shared/components";
import { useAuth } from "@/shared/auth/AuthContext";
import { fmtDate } from "@/shared/datetime";
import { consumptionApi } from "../api";
import { STATUS_PILL, toNumber } from "../rules";
import type { Entry } from "../types";

const SIZE = 20;
const TYPES = [
  { key: "", label: "All" },
  { key: "CONSUMPTION", label: "Consumption" },
  { key: "WASTAGE", label: "Wastage" },
];

/** Consumption › My Entries. What was recorded at the points this login holds, newest
 *  first. A supervisor with `consumption.view_all` can widen it to every point. */
export default function ConsumptionListPage() {
  const navigate = useNavigate();
  const { can } = useAuth();
  const [type, setType] = useState("");
  const [scope, setScope] = useState<"mine" | "all">("mine");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [type, scope, search]);

  const list = useQuery({
    queryKey: ["consumption", "list", type, scope, search, page],
    queryFn: () => consumptionApi.list({
      page, size: SIZE, entry_type: type || undefined, scope, search: search || undefined }),
  });

  const columns: Column<Entry>[] = [
    { key: "no", header: "Entry", render: (e) => <span className="font-semibold text-ink">{e.consumption_no}</span> },
    { key: "type", header: "Type", render: (e) => e.entry_type === "WASTAGE"
      ? <span>Wastage{e.reason ? <span className="text-xs text-muted"> · {e.reason.toLowerCase()}</span> : null}</span>
      : "Consumption" },
    { key: "point", header: "Point", hideOnNarrow: true, render: (e) => e.warehouse_name ?? "—" },
    { key: "date", header: "Date of use", render: (e) => fmtDate(e.consumed_on) },
    { key: "lines", header: "Items", hideOnNarrow: true, render: (e) => e.line_count },
    { key: "qty", header: "Quantity", render: (e) => <span className="tabular-nums">{toNumber(e.total_qty)}</span> },
    { key: "by", header: "Recorded by", hideOnNarrow: true, render: (e) => e.created_by_name ?? "—" },
    { key: "status", header: "Status", render: (e) => {
      const s = STATUS_PILL[e.status] ?? { status: e.status, label: e.status };
      return <StatusPill status={s.status} label={s.label} />;
    } },
  ];

  return (
    <div className="space-y-4">
      <PageHeader title="Consumption entries" actions={
        <Can do="consumption.create">
          <Button onClick={() => navigate("/consumption/new")}>Record</Button>
        </Can>} />
      <div className="flex flex-wrap items-center gap-2">
        {TYPES.map((t) => (
          <button key={t.key} type="button" onClick={() => setType(t.key)}
            className={`min-h-11 rounded-full px-4 text-sm font-semibold ${type === t.key ? "bg-brand text-white" : "bg-content2 text-body hover:bg-brand-050"}`}>
            {t.label}
          </button>
        ))}
        {can("consumption.view_all") && (
          <button type="button" onClick={() => setScope(scope === "mine" ? "all" : "mine")}
            className={`min-h-11 rounded-full px-4 text-sm font-semibold ${scope === "all" ? "bg-brand text-white" : "bg-content2 text-body hover:bg-brand-050"}`}>
            {scope === "all" ? "Every point" : "My points"}
          </button>
        )}
        <input value={search} onChange={(e) => setSearch(e.target.value)}
          placeholder="Search entry, item or point"
          className="ml-auto h-11 w-full rounded-xl border border-line bg-content1 px-3 text-sm sm:w-72" />
      </div>
      {list.error != null && <p className="text-sm font-semibold text-red-600">{errorMessage(list.error)}</p>}
      <ResponsiveList<Entry>
        data={list.data?.items ?? []} columns={columns} keyOf={(e) => e.id}
        loading={list.isLoading} onRowClick={(e) => navigate(`/consumption/${e.id}`)}
        page={page} totalPages={Math.max(1, Math.ceil((list.data?.total ?? 0) / SIZE))}
        onPageChange={setPage}
        empty="No entries yet. Record what you use from the stock you hold."
        renderCard={(e) => (
          <div className="space-y-1">
            <div className="flex justify-between gap-2">
              <span className="font-semibold text-ink">{e.consumption_no}</span>
              <span className="tabular-nums">{toNumber(e.total_qty)}</span>
            </div>
            <div className="text-sm text-body">{e.entry_type === "WASTAGE" ? "Wastage" : "Consumption"} · {fmtDate(e.consumed_on)}</div>
            <div className="text-xs text-muted">{e.warehouse_name} · {e.status === "REVERSED" ? "reversed" : "recorded"}</div>
          </div>)} />
    </div>
  );
}
