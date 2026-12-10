import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/shared/auth/AuthContext";
import { ITEM_CATALOG_STALE_MS, useItemCatalog, type CatalogItem } from "@/shared/catalog/itemCatalog";
import { indentApi } from "../api";

/**
 * What the indent form may offer: the shared item catalog, less the items this
 * requester is not allowed to raise (2026-12-10).
 *
 * Replaces `/api/indents/eligible-items`, which returned a narrowed COPY of the master
 * and stopped at 500 rows — item 501 could not be indented at all. Now the catalog is
 * the one copy every module already holds, and the restriction is a short list of ids
 * fetched per user and cached as long as the catalog. The server still refuses a
 * denied item on save (`eligibility.assert_items_allowed`).
 */
export function useEligibleItems() {
  const { me } = useAuth();
  const catalog = useItemCatalog();
  const denied = useQuery({
    // Per login: a restriction is about who is asking.
    queryKey: ["catalog", "item-denied", me?.employee?.id ?? null],
    queryFn: indentApi.deniedItems,
    staleTime: ITEM_CATALOG_STALE_MS,
    gcTime: 60 * 60_000,
    refetchOnWindowFocus: false,
  });
  const items: CatalogItem[] = useMemo(() => {
    const all = catalog.data ?? [];
    const ids = denied.data?.restricted ? new Set(denied.data.denied_ids) : null;
    return ids ? all.filter((item) => !ids.has(item.id)) : all;
  }, [catalog.data, denied.data]);
  return {
    items,
    // Both must have answered before the list is the right list.
    isLoading: catalog.isLoading || denied.isLoading,
    error: catalog.error ?? denied.error ?? null,
    refetch: () => { void catalog.refetch(); void denied.refetch(); },
  };
}
