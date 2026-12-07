import { api } from "./client";

/** Params every paged list endpoint understands; anything else is the caller's filter. */
export type EveryParams = {
  search?: string; page?: number; size?: number; include_inactive?: boolean;
  [filter: string]: string | number | boolean | undefined;
};

/** The server's biggest page (`MAX_PAGE_SIZE` in core/pagination.py). */
const EVERY_PAGE_SIZE = 500;
/** A runaway guard, not a business limit: 40 pages is 20,000 rows. */
const EVERY_MAX_PAGES = 40;

/**
 * EVERY row of a list, however many pages it takes.
 *
 * A dropdown that asks for one page of `size: 300` silently drops row 301 onwards:
 * no error, the newest entry (the one the user just created) simply isn't offered.
 * Use this wherever a list feeds a dropdown or a cascade that needs the whole set.
 * For a list that grows without bound (serial numbers, ledger rows) do NOT use it:
 * search the server, or page the table.
 */
export async function listEvery<T, P extends EveryParams = EveryParams>(
  list: (params: P) => Promise<{ items: T[]; total: number }>,
  params: Omit<P, "page" | "size"> = {} as Omit<P, "page" | "size">,
): Promise<T[]> {
  const rows: T[] = [];
  for (let page = 1; page <= EVERY_MAX_PAGES; page += 1) {
    const result = await list({ ...params, page, size: EVERY_PAGE_SIZE } as unknown as P);
    rows.push(...result.items);
    if (result.items.length === 0 || rows.length >= result.total) break;
  }
  return rows;
}

/** `listEvery` for a plain GET endpoint that answers `{ items, total }`. */
export async function getEvery<T>(url: string, params: EveryParams = {}): Promise<T[]> {
  return listEvery<T>(
    (p) => api.get<{ items: T[]; total: number }>(url, { params: p }).then((r) => r.data),
    params,
  );
}

/** `getEvery`, answered in the `{ items, total, page, size }` shape a screen already
 *  reads, for an API function that used to return one capped page. */
export async function getEveryPage<T>(url: string, params: EveryParams = {}) {
  const items = await getEvery<T>(url, params);
  return { items, total: items.length, page: 1, size: items.length };
}

/** `listEvery`, answered in the `{ items, total, page, size }` shape a screen already
 *  reads, for an API function that used to return one capped page. */
export async function listEveryPage<T, P extends EveryParams = EveryParams>(
  list: (params: P) => Promise<{ items: T[]; total: number }>,
  params: Omit<P, "page" | "size"> = {} as Omit<P, "page" | "size">,
) {
  const items = await listEvery<T, P>(list, params);
  return { items, total: items.length, page: 1, size: items.length };
}
