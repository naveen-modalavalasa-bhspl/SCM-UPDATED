import { useEffect, useMemo } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { api } from "@/shared/api/client";
import type { ComboOption } from "@/shared/components/Combobox";

/**
 * The item catalog — ONE slim copy of the item master, shared by every item dropdown
 * in every module (2026-12-10).
 *
 * - One list: id, code, name, UOM (+ category, brand, tax, description — what a line
 *   copies when an item is picked). ~100 bytes an item.
 * - Loaded once per login, by the first dropdown that needs it — or earlier, in the
 *   browser's idle time after sign-in (`prefetchItemCatalogWhenIdle`), so the first
 *   dropdown usually opens on a warm cache too.
 * - Kept 30 minutes, then refreshed quietly in the background; the old copy stays on
 *   screen while the new one loads, so nobody sees a spinner for it.
 * - Saving an item refreshes it at once (`invalidateItemCatalog`), so a new item is
 *   offered immediately, not half an hour later.
 * - Cleared on logout and on a position switch (`AuthContext`, `queryClient.clear()`).
 *
 * It is the MASTER, never an access rule. Restrictions are applied on top
 * (`excludeIds`, e.g. the indent's denied items) and every save is checked again on
 * the server.
 */
export interface CatalogItem {
  id: number;
  code: string;
  name: string;
  uom_code: string | null;
  category_id: number | null;
  category_name: string | null;
  brand_name: string | null;
  tax_percent: number | null;
  description: string | null;
}

export const ITEM_CATALOG_KEY = ["catalog", "items"] as const;
export const ITEM_CATALOG_STALE_MS = 30 * 60_000;

export async function fetchItemCatalog(signal?: AbortSignal): Promise<CatalogItem[]> {
  const { data } = await api.get<{ items: CatalogItem[] }>("/api/items/catalog", { signal });
  return data?.items ?? [];
}

export const itemCatalogQuery = {
  queryKey: ITEM_CATALOG_KEY,
  queryFn: ({ signal }: { signal?: AbortSignal }) => fetchItemCatalog(signal),
  staleTime: ITEM_CATALOG_STALE_MS,
  // Held an hour after the last screen using it closes, so going back to a form does
  // not refetch.
  gcTime: 60 * 60_000,
  // The quiet background refresh. Only while the tab is in front: a tab left open
  // overnight does not pull the catalog every half hour for nobody.
  refetchInterval: ITEM_CATALOG_STALE_MS,
  refetchIntervalInBackground: false,
  refetchOnWindowFocus: false,
  retry: 2,
};

/** The whole catalog. `enabled: false` defers the download until it is needed. */
export function useItemCatalog({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({ ...itemCatalogQuery, enabled });
}

/** Refresh the catalog everywhere, now. Call after an item is created, edited,
 *  imported, merged or deactivated. */
export function invalidateItemCatalog(queryClient: QueryClient) {
  return queryClient.invalidateQueries({ queryKey: ITEM_CATALOG_KEY });
}

/** Warm the catalog in the browser's idle time, so the first item dropdown of the
 *  session opens instantly. A no-op when it is already cached and fresh. */
export function prefetchItemCatalogWhenIdle(queryClient: QueryClient): () => void {
  const run = () => { void queryClient.prefetchQuery(itemCatalogQuery); };
  const idle = (window as unknown as {
    requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
    cancelIdleCallback?: (id: number) => void;
  });
  if (idle.requestIdleCallback) {
    const id = idle.requestIdleCallback(run, { timeout: 4_000 });
    return () => idle.cancelIdleCallback?.(id);
  }
  const id = window.setTimeout(run, 1_500);
  return () => window.clearTimeout(id);
}

/** Mount once inside the signed-in shell. */
export function useItemCatalogPrefetch(queryClient: QueryClient, signedIn: boolean) {
  useEffect(() => (signedIn ? prefetchItemCatalogWhenIdle(queryClient) : undefined),
    [queryClient, signedIn]);
}

/** "CODE — Name", the one way an item reads in a closed dropdown. */
export const itemLabel = (item: Pick<CatalogItem, "code" | "name">) =>
  item.code ? `${item.code} — ${item.name ?? ""}`.trim() : item.name ?? "";

/** A catalog row as a dropdown option: the code as a chip, the name, and the unit /
 *  category / brand underneath so two similar names can be told apart at a glance. */
export function catalogOption(item: CatalogItem): ComboOption<number> {
  const hint = [item.uom_code, item.category_name, item.brand_name].filter(Boolean).join(" · ");
  return {
    value: item.id,
    label: itemLabel(item),
    code: item.code,
    name: item.name,
    hint: hint || undefined,
  };
}

/** The catalog as options, less anything excluded (a restriction, an item another
 *  line already holds). Memoised on the inputs. */
export function useItemOptions({ enabled = true, excludeIds }: {
  enabled?: boolean;
  excludeIds?: ReadonlySet<number> | readonly number[] | null;
} = {}) {
  const query = useItemCatalog({ enabled });
  const items = query.data;
  const options = useMemo(() => {
    const excluded = excludeIds
      ? excludeIds instanceof Set ? excludeIds : new Set(excludeIds as readonly number[])
      : null;
    return (items ?? [])
      .filter((item) => !excluded || !excluded.has(item.id))
      .map(catalogOption);
  }, [items, excludeIds]);
  const byId = useMemo(() => new Map((items ?? []).map((item) => [item.id, item])), [items]);
  return { ...query, options, byId, items: items ?? [] };
}

/** Every write to the item master already refreshes `["masters", "items", …]` — the
 *  item form, deactivate, bulk import, the generic master tabs. Riding on that one
 *  signal keeps the shared catalog right from EVERY one of those doors, including ones
 *  written later, without each remembering to call `invalidateItemCatalog`.
 *  Subscribe once, at the app root. Returns the unsubscribe. */
export function linkItemCatalogToMasters(queryClient: QueryClient): () => void {
  let pending = false;
  return queryClient.getQueryCache().subscribe((event) => {
    if (event.type !== "updated" || event.action.type !== "invalidate") return;
    const [scope, path] = event.query.queryKey as unknown[];
    if (scope !== "masters" || path !== "items" || pending) return;
    // Several item queries are invalidated by one save; refresh the catalog once.
    pending = true;
    queueMicrotask(() => {
      pending = false;
      void invalidateItemCatalog(queryClient);
    });
  });
}
