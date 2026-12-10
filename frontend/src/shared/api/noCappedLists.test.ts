import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

/**
 * No list is fetched as ONE capped page by accident (2026-12-10).
 *
 * `api.get(url, { params: { size: 300 } })` returns rows 1–300 and says nothing about
 * row 301 — the dropdown simply does not offer it. That was the defect behind "the
 * dropdown doesn't show all the items" in every module. The fixes are:
 *   - a list that must be whole → `listEvery` / `getEvery` (pages through all of it);
 *   - an item dropdown → the shared catalog (`@/shared/catalog/itemCatalog`);
 *   - a list over a table that grows without bound → keep a cap, but SAY so with
 *     `ListCapNotice` (or `getLookup` + `truncatedAt`) and add it to ALLOWED below.
 *
 * `page_size` is refused outright: no route of this backend reads it (`PageParams`
 * reads `size`), so a call sending it silently gets the default 20 rows.
 */
const SRC = join(__dirname, "..", "..");

/** file → why its literal page size is deliberate. Keep it short and honest. */
const ALLOWED: Record<string, string> = {
  "shared/api/listEvery.ts": "the paging loop itself (500 = server MAX_PAGE_SIZE)",
  "modules/warehouse/pages/WarehouseDemandPoolPage.tsx": "pages through every group, 500 at a time",
  "modules/procurement/pages/ProcurementDemandPoolPage.tsx": "pages through every group, 500 at a time",
  "modules/inventory/pages/LabelsPage.tsx": "search-driven stock rows; ListCapNotice says when cut",
  "modules/warehouse/pages/StockSegregation.tsx": "serials grow without bound; ListCapNotice says when cut",
  "modules/warehouse/pages/PurchaseReturnForm.tsx": "search-driven sources; ListCapNotice says when cut",
  "modules/warehouse/components/ProjectLotsTab.tsx": "units grow without bound; ListCapNotice says when cut",
  "modules/admin/pages/FallbackLogPage.tsx": "a latest-100 log view, not a dropdown",
  "modules/integrations/components/EndpointsPanel.tsx": "a form default (default_size), not a request",
};

const PAGE_SIZE_LITERAL = /(?<![-\w])size:\s*\d{3,}/;
const WRONG_PARAM = /\bpage_size\s*:/;

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      return name === "tests" || name === "node_modules" ? [] : sources(path);
    }
    return /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

describe("list requests", () => {
  const files = sources(SRC).map((path) => ({
    file: relative(SRC, path).split("\\").join("/"),
    text: readFileSync(path, "utf8"),
  }));

  it("never fetch one hard-coded page without saying why", () => {
    const offenders = files
      .filter(({ file, text }) => !(file in ALLOWED) && text.split("\n")
        .some((line) => PAGE_SIZE_LITERAL.test(line) && !line.trim().startsWith("*")
          && !line.trim().startsWith("//")))
      .map(({ file }) => file);
    expect(offenders, "Use listEvery / the item catalog, or cap it with a notice and list it in ALLOWED").toEqual([]);
  });

  it("never send page_size, which no route reads", () => {
    const offenders = files
      .filter(({ text }) => text.split("\n").some((line) => WRONG_PARAM.test(line)
        && !line.trim().startsWith("*") && !line.trim().startsWith("//")))
      .map(({ file }) => file);
    expect(offenders).toEqual([]);
  });

  it("keeps ALLOWED honest: every entry still has a literal page size", () => {
    const stale = Object.keys(ALLOWED).filter((file) => {
      const found = files.find((f) => f.file === file);
      return !found || !found.text.split("\n").some((line) => PAGE_SIZE_LITERAL.test(line)
        || /size: *[A-Z_]+/.test(line) || /default_size/.test(line));
    });
    expect(stale).toEqual([]);
  });
});
