import { Search } from "lucide-react";

/** "Showing 300 of 12,480 serials — search to narrow."
 *
 *  For a list that is capped ON PURPOSE because the table under it grows without
 *  bound (serials, stock rows, units) — loading all of it would be the slow screen,
 *  not the fix. What must never happen is the cap being silent (2026-12-10): a short
 *  list reads as a complete one. Draws nothing when everything is shown. */
export function ListCapNotice({ shown, total, noun = "rows", hint = "search to narrow" }: {
  shown: number;
  total: number | null | undefined;
  noun?: string;
  hint?: string;
}) {
  if (total == null || total <= shown) return null;
  return (
    <div
      role="status"
      className="flex items-center gap-2 rounded-lg border border-warn/30 bg-warn-bg/60 px-3 py-2 text-xs text-warn"
    >
      <Search className="h-3.5 w-3.5 shrink-0" aria-hidden />
      <span>
        Showing <strong>{shown.toLocaleString()}</strong> of{" "}
        <strong>{total.toLocaleString()}</strong> {noun} — {hint}.
      </span>
    </div>
  );
}
