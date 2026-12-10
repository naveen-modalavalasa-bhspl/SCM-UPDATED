import type { AxiosResponse } from "axios";
import { api } from "./client";

/** What a capped dropdown lookup told us about itself (2026-12-10).
 *
 *  A lookup route answers a plain list with a ceiling. When the ceiling cut the
 *  answer, the server says so in two headers (`app/shared/lookup.py`) and leaves the
 *  body unchanged, so every existing caller keeps working. This is the one reader of
 *  them: a dropdown fed by `getLookup` knows "first 1,000 of more" from "all 37". */
export interface LookupResult<T> {
  items: T[];
  /** True when the server had more rows than it sent. */
  truncated: boolean;
  /** The ceiling it cut at, when it did. */
  limit: number | null;
}

export const TRUNCATED_HEADER = "x-result-truncated";
export const LIMIT_HEADER = "x-result-limit";

/** The truncation the server reported on a response. Header names are lower-case on
 *  axios' side whatever the server wrote. */
export function readTruncation(headers: AxiosResponse["headers"] | Record<string, unknown> | undefined) {
  const raw = headers as Record<string, unknown> | undefined;
  const truncated = String(raw?.[TRUNCATED_HEADER] ?? "").toLowerCase() === "true";
  const limit = Number(raw?.[LIMIT_HEADER]);
  return { truncated, limit: truncated && Number.isFinite(limit) && limit > 0 ? limit : null };
}

/** GET a lookup that answers a list (or `{ items }`), with its truncation. */
export async function getLookup<T>(
  url: string,
  params?: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<LookupResult<T>> {
  const response = await api.get<T[] | { items: T[] }>(url, { params, signal });
  const body = response.data;
  const items = Array.isArray(body) ? body : body?.items ?? [];
  return { items, ...readTruncation(response.headers) };
}
