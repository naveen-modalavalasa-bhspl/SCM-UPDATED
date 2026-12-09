import { api } from "@/shared/api/client";
import type { Entry, EntryInput, Meta, Page, Point, StockLine } from "./types";

export const consumptionApi = {
  meta: () => api.get<Meta>("/api/consumption/meta").then((r) => r.data),
  points: () => api.get<Point[]>("/api/consumption/my-points").then((r) => r.data),
  stock: (params: { page?: number; size?: number; search?: string; warehouse_id?: number }) =>
    api.get<Page<StockLine>>("/api/consumption/my-stock", { params }).then((r) => r.data),
  list: (params: {
    page?: number; size?: number; entry_type?: string; status?: string; search?: string;
    scope?: "mine" | "all"; date_from?: string; date_to?: string; warehouse_id?: number;
  }) => api.get<Page<Entry>>("/api/consumption", { params }).then((r) => r.data),
  get: (id: number) => api.get<Entry>(`/api/consumption/${id}`).then((r) => r.data),
  create: (body: EntryInput) => api.post<Entry>("/api/consumption", body).then((r) => r.data),
  reverse: (id: number, reason: string) =>
    api.post<Entry>(`/api/consumption/${id}/reverse`, { reason }).then((r) => r.data),
};
