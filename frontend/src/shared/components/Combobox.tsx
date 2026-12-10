import {
  Fragment, useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode,
} from "react";
import { AlertTriangle, Check, ChevronDown, RotateCw, Search, X } from "lucide-react";
import { optionWindow } from "./optionWindow";

/**
 * The searchable dropdown every long list uses (2026-12-10) — items, warehouses,
 * vendors, organisations. Moved here from `modules/indents/components/ItemCombobox`,
 * which re-exports it, so procurement, returns and the warehouse stop importing a
 * component out of another module.
 *
 * What it does that a plain list does not:
 * - **Every row is searchable; rows are DRAWN lazily.** The first 60 matches are put
 *   on screen and 60 more each time the list is scrolled near its end, so a catalog of
 *   20,000 opens as fast as one of 20. The chosen option is always drawn.
 * - **Skeleton rows while loading**, never a blank box that reads as "no data".
 * - **It says what it holds**: "1,284 items", "Showing 120 of 1,284 — scroll or keep
 *   typing", and, when the server cut the list (`truncated`), that more exist than were
 *   sent — so a short list is never mistaken for a complete one.
 * - **Reads fast**: the code as a chip, the name with the typed text highlighted, the
 *   unit / category underneath; a tick on the chosen one; a reason on a disabled one.
 * - **Keyboard**: ↑ ↓ Home End to move, Enter to pick, Esc to close, and the screen
 *   reader follows (`aria-activedescendant`).
 * - **A failed load says so and offers Retry**, rather than looking empty.
 */
export interface ComboOption<V extends string | number = number> {
  value: V;
  /** The full text — shown in the closed box and searched. */
  label: string;
  /** Drawn as a mono chip before the name, when given. */
  code?: string | null;
  /** The name beside the chip, when `code` is given (else `label` is drawn). */
  name?: string | null;
  /** A muted second line: unit, category, brand, place… Also searched. */
  hint?: string | null;
  isDisabled?: boolean;
  /** Why it is disabled, shown on the row ("Already on line 2"). */
  disabledReason?: string;
}

export const FIRST_DRAW = 60;
export const DRAW_STEP = 60;

/** The words typed, lower-cased. "nitrile  gloves" → ["nitrile", "gloves"]. */
export const searchWords = (query: string) =>
  query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);

/** Every typed word must appear somewhere in the label or the hint, in any order —
 *  "gloves nitrile", "nitrile gl" and "0033 reagent" all find what a person means. */
export function filterComboOptions<O extends ComboOption<string | number>>(options: O[], query: string): O[] {
  const words = searchWords(query);
  if (!words.length) return options;
  return options.filter((option) => {
    const haystack = `${option.label} ${option.hint ?? ""}`.toLocaleLowerCase();
    return words.every((word) => haystack.includes(word));
  });
}

/** The text with every typed word wrapped for highlighting. */
export function Highlight({ text, query }: { text: string; query: string }) {
  const words = searchWords(query);
  if (!words.length || !text) return <>{text}</>;
  const lower = text.toLocaleLowerCase();
  // Mark each character covered by any word, then emit runs — overlapping words
  // ("cot", "cotton") come out as one mark, never nested ones.
  const marked = new Array<boolean>(text.length).fill(false);
  const alnum = /[\p{L}\p{N}]/u;
  for (const word of words) {
    for (let at = lower.indexOf(word); at !== -1; at = lower.indexOf(word, at + 1)) {
      // A one-character word ("1") is marked only where it stands on its own — every
      // "1" inside "101010-0015" lit up is noise, not a reading aid.
      if (word.length === 1 && (alnum.test(lower[at - 1] ?? "") || alnum.test(lower[at + 1] ?? ""))) {
        continue;
      }
      for (let i = at; i < at + word.length; i += 1) marked[i] = true;
    }
  }
  const parts: ReactNode[] = [];
  let start = 0;
  for (let i = 1; i <= text.length; i += 1) {
    if (i === text.length || marked[i] !== marked[start]) {
      const run = text.slice(start, i);
      parts.push(marked[start]
        ? <mark key={start} className="rounded-sm bg-brand/15 px-0.5 font-semibold text-inherit">{run}</mark>
        : <Fragment key={start}>{run}</Fragment>);
      start = i;
    }
  }
  return <>{parts}</>;
}

/** Six shimmering rows of uneven length — the shape of a list that is coming. */
export function OptionSkeleton({ rows = 6 }: { rows?: number }) {
  const widths = ["w-3/4", "w-1/2", "w-2/3", "w-5/6", "w-2/5", "w-3/5"];
  return (
    <div aria-hidden className="space-y-1 p-1">
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="flex items-center gap-2 rounded-lg px-3 py-2.5">
          <div className="h-5 w-20 shrink-0 animate-pulse rounded-md bg-line" />
          <div className={`h-3.5 animate-pulse rounded bg-line/80 ${widths[i % widths.length]}`} />
        </div>
      ))}
    </div>
  );
}

export function Combobox<V extends string | number = number>({
  value,
  onChange,
  options,
  onQueryChange,
  onDisabledSelect,
  isLoading = false,
  isInvalid = false,
  isDisabled = false,
  errorId,
  placeholder = "Type or select…",
  ariaLabel = "Item",
  noun = "item",
  nounPlural,
  truncatedAt = null,
  loadError = null,
  onRetry,
  clearable = false,
}: {
  value: V | "";
  onChange: (value: V | "") => void;
  options: ComboOption<V>[];
  /** Typed text, for screens that also search the server. */
  onQueryChange?: (query: string) => void;
  onDisabledSelect?: (value: V) => void;
  isLoading?: boolean;
  isInvalid?: boolean;
  isDisabled?: boolean;
  errorId?: string;
  placeholder?: string;
  ariaLabel?: string;
  /** What one option is, for the counts and messages ("item", "warehouse"). */
  noun?: string;
  nounPlural?: string;
  /** The server's ceiling when it cut the list (`getLookup().limit`). */
  truncatedAt?: number | null;
  /** A failed load: drawn as an error with Retry instead of an empty list. */
  loadError?: unknown;
  onRetry?: () => void;
  /** Show an × to clear the choice. */
  clearable?: boolean;
}) {
  const plural = nounPlural ?? `${noun}s`;
  const selectedLabel = options.find((option) => option.value === value)?.label ?? "";
  const listboxId = useId();
  const [query, setQuery] = useState(selectedLabel);
  const [open, setOpen] = useState(false);
  const [drawLimit, setDrawLimit] = useState(FIRST_DRAW);
  const [active, setActive] = useState(-1);
  const listRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const typed = query === selectedLabel ? "" : query;
  const filtered = useMemo(() => filterComboOptions(options, typed), [options, typed]);
  const drawn = useMemo(
    () => optionWindow(filtered, (option) => option.value === value, drawLimit),
    [filtered, value, drawLimit],
  );

  useEffect(() => { setQuery(selectedLabel); }, [selectedLabel]);
  useEffect(() => {
    if (query !== selectedLabel) onQueryChange?.(query);
  }, [onQueryChange, query, selectedLabel]);
  // A new search starts at the top with a fresh window.
  useEffect(() => {
    setDrawLimit(FIRST_DRAW);
    setActive(typed ? 0 : -1);
    if (listRef.current) listRef.current.scrollTop = 0;
  }, [typed]);

  const close = useCallback(() => {
    setOpen(false);
    setActive(-1);
    setDrawLimit(FIRST_DRAW);
  }, []);

  const select = (option: ComboOption<V>) => {
    if (option.isDisabled) {
      onDisabledSelect?.(option.value);
      setQuery(selectedLabel);
      close();
      return;
    }
    onChange(option.value);
    setQuery(option.label);
    close();
  };

  // Lazy drawing: near the end of what is drawn, draw the next batch.
  const onScroll = () => {
    const el = listRef.current;
    if (!el || drawn.hidden === 0) return;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 120) {
      setDrawLimit((limit) => limit + DRAW_STEP);
    }
  };

  // Keep the keyboard's row in view, and draw more if it walks off the end.
  useEffect(() => {
    if (!open || active < 0) return;
    if (active >= drawn.shown.length - 3 && drawn.hidden > 0) {
      setDrawLimit((limit) => limit + DRAW_STEP);
    }
    const row = listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`);
    row?.scrollIntoView?.({ block: "nearest" });
  }, [active, open, drawn.shown.length, drawn.hidden]);

  const move = (to: number) => {
    const count = drawn.shown.length;
    if (!count) return;
    setActive(Math.max(0, Math.min(count - 1, to)));
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (isDisabled) return;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        if (!open) { setOpen(true); setActive(0); return; }
        move(active + 1);
        return;
      case "ArrowUp":
        event.preventDefault();
        if (!open) { setOpen(true); return; }
        move(active - 1);
        return;
      case "Home":
        if (open) { event.preventDefault(); move(0); }
        return;
      case "End":
        if (open) { event.preventDefault(); setDrawLimit(Number.MAX_SAFE_INTEGER); move(filtered.length - 1); }
        return;
      case "Enter":
        if (open && active >= 0 && drawn.shown[active]) {
          event.preventDefault();
          select(drawn.shown[active]);
        }
        return;
      case "Escape":
        if (open) {
          event.preventDefault();
          setQuery(selectedLabel);
          close();
        }
        return;
      default:
    }
  };

  const showSkeleton = isLoading && options.length === 0;
  const failed = !isLoading && loadError != null && options.length === 0;
  const activeId = active >= 0 && drawn.shown[active]
    ? `${listboxId}-opt-${active}` : undefined;
  const count = (n: number) => `${n.toLocaleString()} ${n === 1 ? noun : plural}`;

  return (
    <div className="relative">
      <div className={`group flex min-h-11 items-center rounded-xl border bg-content1 transition-shadow focus-within:ring-2 ${
        isInvalid
          ? "border-bad focus-within:border-bad focus-within:ring-bad/20"
          : "border-line focus-within:border-brand focus-within:ring-brand/20"
      } ${isDisabled ? "opacity-60" : ""}`}>
        <Search aria-hidden className="ml-3 h-4 w-4 shrink-0 text-muted transition-colors group-focus-within:text-brand" />
        <input
          ref={inputRef}
          role="combobox"
          aria-label={ariaLabel}
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={listboxId}
          aria-activedescendant={open ? activeId : undefined}
          aria-invalid={isInvalid || undefined}
          aria-describedby={isInvalid ? errorId : undefined}
          aria-busy={isLoading || undefined}
          value={query}
          placeholder={showSkeleton ? `Loading ${plural}…` : placeholder}
          disabled={isDisabled}
          autoComplete="off"
          onFocus={() => { if (!isDisabled) setOpen(true); }}
          onBlur={() => window.setTimeout(() => {
            close();
            if (query !== selectedLabel) setQuery(selectedLabel);
          }, 100)}
          onKeyDown={onKeyDown}
          onChange={(event) => {
            if (isDisabled) return;
            const nextQuery = event.target.value;
            setQuery(nextQuery);
            if (nextQuery === "" && value !== "") onChange("");
            setOpen(true);
          }}
          className="h-11 min-w-0 flex-1 bg-transparent px-2.5 text-sm text-ink outline-none placeholder:text-muted disabled:cursor-not-allowed"
        />
        {isLoading && options.length > 0 && (
          <span aria-hidden className="mr-1 h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-brand/25 border-t-brand" />
        )}
        {clearable && value !== "" && !isDisabled && (
          <button
            type="button"
            aria-label={`Clear ${noun}`}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => { onChange(""); setQuery(""); inputRef.current?.focus(); }}
            className="grid h-11 w-9 place-items-center text-muted hover:text-body"
          >
            <X className="h-4 w-4" />
          </button>
        )}
        <button
          type="button"
          aria-label={`Toggle ${noun} options`}
          disabled={isDisabled}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => { setOpen((current) => !current); inputRef.current?.focus(); }}
          className="grid h-11 w-11 place-items-center rounded-r-xl text-muted hover:text-body disabled:cursor-not-allowed"
        >
          <ChevronDown className={`h-4 w-4 transition-transform duration-200 ${open ? "rotate-180" : ""}`} />
        </button>
      </div>

      {open && (
        <div className="absolute z-30 mt-1.5 w-full pop-in overflow-hidden rounded-xl border border-line bg-content1 shadow-xl ring-1 ring-black/5">
          <div
            id={listboxId}
            ref={listRef}
            role="listbox"
            aria-label={ariaLabel}
            onScroll={onScroll}
            className="max-h-72 overflow-y-auto overscroll-contain p-1"
          >
            {showSkeleton && <OptionSkeleton />}

            {failed && (
              <div className="flex flex-col items-center gap-2 px-3 py-5 text-center text-sm">
                <AlertTriangle className="h-5 w-5 text-warn" aria-hidden />
                <span className="text-body">Couldn’t load the {plural}.</span>
                {onRetry && (
                  <button
                    type="button"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={onRetry}
                    className="inline-flex min-h-9 items-center gap-1.5 rounded-lg px-3 text-sm font-semibold text-brand hover:bg-brand/10"
                  >
                    <RotateCw className="h-3.5 w-3.5" aria-hidden /> Retry
                  </button>
                )}
              </div>
            )}

            {drawn.shown.map((option, index) => {
              const chosen = option.value === value;
              const isActive = index === active;
              return (
                <button
                  key={String(option.value)}
                  id={`${listboxId}-opt-${index}`}
                  data-index={index}
                  type="button"
                  role="option"
                  aria-label={option.label}
                  aria-selected={chosen}
                  aria-disabled={option.isDisabled || undefined}
                  tabIndex={-1}
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseMove={() => { if (!isActive) setActive(index); }}
                  onClick={() => select(option)}
                  className={`flex w-full items-start gap-2 rounded-lg px-3 py-2 text-left text-sm transition-colors ${
                    option.isDisabled
                      ? "cursor-not-allowed text-muted opacity-50"
                      : chosen
                        ? "bg-brand/10 text-brand"
                        : isActive
                          ? "bg-content2 text-ink"
                          : "text-body"
                  }`}
                >
                  <span className="min-w-0 flex-1">
                    <span className="flex min-w-0 items-center gap-2">
                      {option.code && (
                        <span className="shrink-0 rounded-md border border-line bg-content2 px-1.5 py-0.5 font-mono text-[11px] leading-none tracking-tight text-muted">
                          <Highlight text={option.code} query={typed} />
                        </span>
                      )}
                      <span className={`truncate ${chosen ? "font-semibold" : "font-medium"}`}>
                        <Highlight text={option.code ? option.name ?? option.label : option.label} query={typed} />
                      </span>
                    </span>
                    {(option.hint || (option.isDisabled && option.disabledReason)) && (
                      <span className="mt-0.5 block truncate text-xs text-muted">
                        {option.isDisabled && option.disabledReason
                          ? option.disabledReason
                          : <Highlight text={option.hint ?? ""} query={typed} />}
                      </span>
                    )}
                  </span>
                  {chosen && <Check aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />}
                </button>
              );
            })}

            {drawn.hidden > 0 && (
              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => setDrawLimit((limit) => limit + DRAW_STEP * 4)}
                className="mt-1 w-full rounded-lg py-2 text-center text-xs font-semibold text-brand hover:bg-brand/10"
              >
                Show more
              </button>
            )}

            {!isLoading && !failed && filtered.length === 0 && (
              <div className="px-3 py-5 text-center text-sm">
                {typed.trim() ? (
                  <>
                    <p className="text-body">No {noun} matches “{typed.trim()}”.</p>
                    <p className="mt-1 text-xs text-muted">Try part of the name, or the code.</p>
                  </>
                ) : (
                  <p className="text-muted">No {plural} to choose from.</p>
                )}
              </div>
            )}
          </div>

          {!showSkeleton && !failed && filtered.length > 0 && (
            <div
              aria-live="polite"
              className="flex items-center justify-between gap-2 border-t border-line bg-content2/60 px-3 py-1.5 text-[11px] text-muted"
            >
              <span>
                {drawn.hidden > 0
                  ? `Showing ${drawn.shown.length.toLocaleString()} of ${count(drawn.matched)} — scroll or keep typing`
                  : typed ? `${count(drawn.matched)} match` : count(drawn.matched)}
              </span>
              <span className="hidden shrink-0 sm:inline">↑↓ move · Enter pick · Esc close</span>
            </div>
          )}
          {truncatedAt != null && !failed && (
            <div className="flex items-center gap-1.5 border-t border-line bg-warn-bg/60 px-3 py-1.5 text-[11px] text-warn">
              <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden />
              More than {truncatedAt.toLocaleString()} {plural} — type to search the rest.
            </div>
          )}
        </div>
      )}
    </div>
  );
}
