import { useState } from "react";
import { useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Modal, ModalBody, ModalContent, ModalFooter, ModalHeader } from "@heroui/react";
import {
  BackLink, Button, Card, Field, PageHeader, StatusPill, Textarea, errorMessage, useToast,
} from "@/shared/components";
import { fmtDate } from "@/shared/datetime";
import { consumptionApi } from "../api";
import { STATUS_PILL, toNumber } from "../rules";

/** One entry: what was taken, from where, by whom — and, while it stands, a way to take
 *  it back. A reversal puts the stock back where it came from and keeps both rows. */
export default function ConsumptionDetailPage() {
  const { id } = useParams();
  const entryId = Number(id);
  const toast = useToast();
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");

  const entry = useQuery({
    queryKey: ["consumption", "entry", entryId],
    queryFn: () => consumptionApi.get(entryId),
    enabled: Number.isFinite(entryId),
  });
  const reverse = useMutation({
    mutationFn: () => consumptionApi.reverse(entryId, reason.trim()),
    onSuccess: (e) => {
      void qc.invalidateQueries({ queryKey: ["consumption"] });
      setAsking(false); setReason("");
      toast.success(`${e.consumption_no} reversed — ${toNumber(e.total_qty)} back on the shelf`);
    },
  });

  if (entry.error != null) {
    return (
      <div className="space-y-3">
        <BackLink to="/consumption" label="Back to entries" />
        <p className="text-sm font-semibold text-red-600">{errorMessage(entry.error)}</p>
      </div>);
  }
  const e = entry.data;
  if (!e) return <p className="text-sm text-muted">Loading…</p>;
  const pill = STATUS_PILL[e.status] ?? { status: e.status, label: e.status };

  return (
    <div className="space-y-4">
      <BackLink to="/consumption" label="Back to entries" />
      <PageHeader title={e.consumption_no} actions={e.can_reverse
        ? <Button variant="dangerSoft" onClick={() => setAsking(true)}>Reverse entry</Button> : undefined} />
      <Card>
        <div className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
          <Fact label="Status"><StatusPill status={pill.status} label={pill.label} /></Fact>
          <Fact label="Type">{e.entry_type === "WASTAGE" ? "Wastage" : "Consumption"}</Fact>
          {e.reason && <Fact label="Reason">{e.reason.charAt(0) + e.reason.slice(1).toLowerCase()}</Fact>}
          <Fact label="Point">{e.warehouse_name ?? "—"}</Fact>
          <Fact label="Date of use">{fmtDate(e.consumed_on)}</Fact>
          <Fact label="Recorded by">{e.created_by_name ?? "—"}</Fact>
          <Fact label="Total quantity"><span className="tabular-nums">{toNumber(e.total_qty)}</span></Fact>
        </div>
        {e.remarks && <p className="mt-3 text-sm text-body">{e.remarks}</p>}
        {e.status === "REVERSED" && (
          <p className="mt-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-800">
            Reversed by {e.reversed_by_name ?? "someone"}{e.reversed_at ? ` on ${fmtDate(e.reversed_at)}` : ""}:{" "}
            {e.reversal_reason}. The stock went back where it came from.
          </p>
        )}
      </Card>

      <Card>
        <h2 className="mb-2 text-base font-semibold text-ink">Items</h2>
        <ul className="divide-y divide-line">
          {e.items.map((l) => (
            <li key={l.id} className="flex items-center justify-between gap-3 py-2 text-sm">
              <span className="min-w-0">
                <span className="font-semibold text-ink">{l.item_name}</span>
                <span className="block text-xs text-muted">{l.item_code}
                  {l.batch_no ? ` · batch ${l.batch_no}` : ""}{l.expiry_date ? ` · exp ${fmtDate(l.expiry_date)}` : ""}</span>
              </span>
              <span className="shrink-0 font-semibold tabular-nums">{toNumber(l.quantity)} {l.uom_code ?? ""}</span>
            </li>
          ))}
        </ul>
      </Card>

      <Modal isOpen={asking} onClose={() => setAsking(false)}>
        <ModalContent>
          <ModalHeader>Reverse {e.consumption_no}?</ModalHeader>
          <ModalBody className="space-y-3">
            <p className="text-sm text-body">
              {toNumber(e.total_qty)} goes back on the shelf at {e.warehouse_name}. The entry stays on
              record, marked reversed. This cannot be undone — record a new entry if it was right after all.
            </p>
            <Field label="Why is it being reversed?" required>
              <Textarea value={reason} maxLength={1000}
                onChange={(ev: React.ChangeEvent<HTMLInputElement>) => setReason(ev.target.value)} />
            </Field>
            {reverse.error != null && <p className="text-sm font-semibold text-red-600">{errorMessage(reverse.error)}</p>}
          </ModalBody>
          <ModalFooter>
            <Button variant="ghost" onClick={() => setAsking(false)}>Keep it</Button>
            <Button variant="danger" disabled={reason.trim().length < 3 || reverse.isPending}
              onClick={() => reverse.mutate()}>{reverse.isPending ? "Reversing…" : "Reverse entry"}</Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
    </div>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-xs text-muted">{label}</div>
      <div className="font-medium text-ink">{children}</div>
    </div>
  );
}
