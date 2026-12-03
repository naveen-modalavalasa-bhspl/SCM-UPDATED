import { describe, expect, it, vi } from "vitest";
import { listEvery } from "./listEvery";

const rows = (from: number, to: number) =>
  Array.from({ length: to - from + 1 }, (_, i) => ({ id: from + i }));

describe("listEvery", () => {
  it("keeps asking until every row has arrived, so row 501 is not dropped", async () => {
    const list = vi.fn(async ({ page }: { page?: number }) =>
      page === 1 ? { items: rows(1, 500), total: 620 }
                 : { items: rows(501, 620), total: 620 });
    const all = await listEvery(list);
    expect(all).toHaveLength(620);
    expect(all[619].id).toBe(620);
    expect(list).toHaveBeenCalledTimes(2);
    expect(list.mock.calls[0][0]).toMatchObject({ page: 1, size: 500 });
  });

  it("asks once when everything fits on the first page", async () => {
    const list = vi.fn(async () => ({ items: rows(1, 140), total: 140 }));
    expect(await listEvery(list)).toHaveLength(140);
    expect(list).toHaveBeenCalledTimes(1);
  });

  it("passes the caller's filters through on every page", async () => {
    const list = vi.fn(async (_params: { search?: string }) => ({ items: rows(1, 3), total: 3 }));
    await listEvery(list, { search: "tab" });
    expect(list.mock.calls[0][0]).toMatchObject({ search: "tab" });
  });

  it("stops on an empty page rather than looping when total overstates", async () => {
    const list = vi.fn(async ({ page }: { page?: number }) =>
      page === 1 ? { items: rows(1, 500), total: 900 } : { items: [], total: 900 });
    expect(await listEvery(list)).toHaveLength(500);
    expect(list).toHaveBeenCalledTimes(2);
  });
});
