import { useEffect, useState } from "react";
import { Modal, ModalBody, ModalContent, ModalFooter, ModalHeader } from "@heroui/react";
import { ArrowRight, CheckCircle2, Landmark, Lightbulb, MapPinned, PencilLine, ShieldCheck } from "lucide-react";
import { Button, ConfirmModal, Textarea } from "@/shared/components";
import { inr } from "../invoiceMath";
import type { TaxMode } from "../invoiceMath";
import { InvoiceSheet, type SheetInvoice } from "./InvoiceSheet";

const MODES: { value: TaxMode; title: string; when: string; example: string; icon: typeof Landmark }[] = [
  {
    value: "CGST_SGST",
    title: "CGST + SGST",
    when: "Same state — the goods stay inside the state (e.g. Andhra Pradesh to Andhra Pradesh).",
    example: "5% GST → 2.5% CGST + 2.5% SGST",
    icon: Landmark,
  },
  {
    value: "IGST",
    title: "IGST",
    when: "Different state — the goods cross a state border (e.g. Andhra Pradesh to Telangana).",
    example: "5% GST → 5% IGST",
    icon: MapPinned,
  },
];

/**
 * The first question, asked before the form opens: how is tax charged? The suggestion
 * comes from the two GSTINs' state codes (else the address states) and says why; the
 * person chooses. It can be changed again on the form.
 */
export function TaxModeDialog({ open, suggested, reason, onChoose, onCancel }: {
  open: boolean;
  suggested: TaxMode;
  reason?: string;
  onChoose: (mode: TaxMode) => void;
  onCancel: () => void;
}) {
  const [mode, setMode] = useState<TaxMode>(suggested);
  useEffect(() => setMode(suggested), [suggested]);
  return (
    <Modal isOpen={open} onClose={onCancel} size="2xl" placement="center"
           classNames={{ base: "rounded-2xl border border-line/70" }}>
      <ModalContent>
        <ModalHeader className="flex flex-col gap-1 pb-1">
          <span className="text-lg font-bold text-ink">How is tax charged on this invoice?</span>
          <span className="text-sm font-normal text-muted">You can change this on the form at any time before submitting.</span>
        </ModalHeader>
        <ModalBody className="gap-3">
          <div role="radiogroup" aria-label="Tax type" className="grid gap-3 sm:grid-cols-2">
            {MODES.map((option) => {
              const active = mode === option.value;
              const isSuggested = suggested === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => setMode(option.value)}
                  onDoubleClick={() => onChoose(option.value)}
                  className={`relative flex min-h-[150px] flex-col gap-2 rounded-2xl border-2 p-4 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/40 ${
                    active ? "border-brand bg-brand-050 shadow-sm" : "border-line bg-content1 hover:border-brand/40"
                  }`}
                >
                  <span className="flex items-center justify-between">
                    <span className={`flex h-10 w-10 items-center justify-center rounded-xl ${active ? "bg-brand text-white" : "bg-content2 text-muted"}`}>
                      <option.icon className="h-5 w-5" aria-hidden />
                    </span>
                    {active
                      ? <CheckCircle2 className="h-5 w-5 text-brand" aria-hidden />
                      : <span className="h-5 w-5 rounded-full border-2 border-line" aria-hidden />}
                  </span>
                  <span className="text-base font-bold text-ink">{option.title}</span>
                  <span className="text-[13px] leading-snug text-body">{option.when}</span>
                  <span className="mt-auto inline-flex w-fit rounded-md bg-content2 px-2 py-0.5 font-mono text-[12px] text-ink">{option.example}</span>
                  {isSuggested && (
                    <span className="absolute -top-2.5 right-4 rounded-full bg-ok px-2.5 py-0.5 text-[11px] font-semibold text-white shadow">Suggested</span>
                  )}
                </button>
              );
            })}
          </div>
          {reason && (
            <p className="flex items-start gap-2 rounded-xl bg-content2/70 px-3 py-2 text-[13px] text-body">
              <Lightbulb className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden />
              <span><span className="font-semibold">Why suggested:</span> {reason}</span>
            </p>
          )}
        </ModalBody>
        <ModalFooter>
          <Button variant="ghost" onClick={onCancel}>Cancel</Button>
          <Button onClick={() => onChoose(mode)}>Continue with {mode === "IGST" ? "IGST" : "CGST + SGST"} <ArrowRight className="h-4 w-4" /></Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}

/**
 * Confirmation ONE: the whole invoice, exactly as it will print, and one question —
 * are the prices and the tax right? "Edit" goes back to the form with nothing lost.
 */
export function InvoiceReviewDialog({ open, invoice, numberPreview, warnings, onEdit, onConfirm }: {
  open: boolean;
  invoice: SheetInvoice | null;
  numberPreview?: string | null;
  warnings: string[];
  onEdit: () => void;
  onConfirm: () => void;
}) {
  return (
    <Modal isOpen={open && !!invoice} onClose={onEdit} size="5xl" scrollBehavior="inside"
           classNames={{ base: "rounded-2xl border border-line/70 max-w-[1200px]" }}>
      <ModalContent>
        <ModalHeader className="flex flex-col gap-1">
          <span className="flex items-center gap-2 text-lg font-bold text-ink">
            <ShieldCheck className="h-5 w-5 text-brand" aria-hidden /> Step 1 of 2 — Check the invoice
          </span>
          <span className="text-sm font-normal text-muted">
            This is exactly what will be printed and sent for approval. Check every rate, the tax and NET PAYABLE.
          </span>
        </ModalHeader>
        <ModalBody className="bg-content2/40 py-4">
          {warnings.length > 0 && (
            <ul className="space-y-1 rounded-xl border border-warn/30 bg-warn-bg px-4 py-3 text-[13px] text-warn">
              {warnings.map((w) => <li key={w}>• {w}</li>)}
            </ul>
          )}
          {invoice && <InvoiceSheet invoice={invoice} numberPreview={numberPreview} compact />}
        </ModalBody>
        <ModalFooter className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-body">
            NET PAYABLE <span className="font-display text-lg font-bold text-brand">₹ {inr(invoice?.net_payable)}</span>
          </p>
          <div className="flex gap-2">
            <Button variant="subtle" onClick={onEdit}><PencilLine className="h-4 w-4" /> Edit</Button>
            <Button onClick={onConfirm}>Looks right — continue <ArrowRight className="h-4 w-4" /></Button>
          </div>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}

/** Confirmation TWO: the final yes, naming the number, the amount and the tax. */
export function SubmitConfirm({ open, number, amount, mode, busy, error, onConfirm, onClose }: {
  open: boolean;
  number?: string | null;
  amount: number;
  mode: TaxMode;
  busy: boolean;
  error?: unknown;
  onConfirm: () => void;
  onClose: () => void;
}) {
  return (
    <ConfirmModal
      isOpen={open}
      title="Step 2 of 2 — Submit for approval?"
      tone="warning"
      confirmLabel={busy ? "Submitting…" : "Yes, submit"}
      busy={busy}
      error={error}
      onConfirm={onConfirm}
      onClose={onClose}
      message={
        <span>
          Invoice <span className="font-mono font-semibold">{number || "(numbered on submit)"}</span> for{" "}
          <span className="font-semibold">₹ {inr(amount)}</span> ({mode === "IGST" ? "IGST" : "CGST + SGST"}) goes to approval.
          {" "}<span className="font-semibold">Prices and tax are locked once it is submitted.</span>
        </span>
      }
    />
  );
}

/** Approve / return / reject — a reason is asked for the last two. */
export function DecisionDialog({ action, number, busy, error, onConfirm, onClose }: {
  action: "approve" | "return" | "reject" | "cancel" | null;
  number?: string | null;
  busy: boolean;
  error?: unknown;
  onConfirm: (remarks: string) => void;
  onClose: () => void;
}) {
  const [remarks, setRemarks] = useState("");
  useEffect(() => setRemarks(""), [action]);
  if (!action) return null;
  const copy = {
    approve: { title: `Approve ${number ?? "this invoice"}?`, label: "Approve", tone: "info" as const,
      message: "Once approved the invoice is final and read-only, and the receiving site sees it on its acknowledgement." },
    return: { title: `Return ${number ?? "this invoice"} for correction?`, label: "Return", tone: "warning" as const,
      message: "It goes back to whoever raised it, to re-price and resubmit. Say what to fix." },
    reject: { title: `Reject ${number ?? "this invoice"}?`, label: "Reject", tone: "danger" as const,
      message: "A rejected invoice is closed. A new one can be raised for the issue." },
    cancel: { title: "Cancel this invoice?", label: "Cancel invoice", tone: "danger" as const,
      message: "The issue goes back to “Needs an invoice”. Nothing else changes." },
  }[action];
  const needsReason = action !== "approve";
  return (
    <ConfirmModal
      isOpen
      title={copy.title}
      tone={copy.tone}
      confirmLabel={busy ? "Working…" : copy.label}
      busy={busy}
      error={error}
      confirmDisabled={needsReason && !remarks.trim()}
      onConfirm={() => onConfirm(remarks.trim())}
      onClose={onClose}
      message={copy.message}
    >
      <span className="mb-1 block text-sm font-medium text-body">
        {needsReason ? "Reason (required)" : "Comment (optional)"}
      </span>
      <Textarea
        aria-label={needsReason ? "Reason" : "Comment"}
        value={remarks}
        onChange={(event) => setRemarks((event.target as HTMLInputElement).value)}
        minRows={2}
        maxLength={500}
      />
    </ConfirmModal>
  );
}
