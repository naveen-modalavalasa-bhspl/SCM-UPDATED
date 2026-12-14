import { render, screen } from "@testing-library/react";
import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

let granted: string[] = [];
vi.mock("@/shared/auth/AuthContext", () => ({
  useAuth: () => ({ can: (code: string) => granted.includes(code) }),
}));

import { CombinationPicker, useMayPickBrand } from "./index";

const options = [
  { id: 1, item_id: 42, label: "Logitech", is_active: true, brand_id: 7, brand_name: "Logitech" },
  { id: 2, item_id: 42, label: "Dell", is_active: true, brand_id: 9, brand_name: "Dell" },
];
const logitech = { brand_id: 7, brand_name: "Logitech", combination_any: false };

describe("no brand section without the document's brand permission (2026-12-14)", () => {
  it("without it, the picker draws nothing at all", () => {
    granted = ["po.create"];
    const { container } = render(
      <CombinationPicker options={options} value={logitech} onChange={() => {}}
                         permission="po.change_brand" ariaLabel="Brand" />);
    expect(container.innerHTML).toBe("");
    expect(screen.queryByText("Logitech")).toBeNull();
  });

  it("with it, is the ordinary picker", () => {
    granted = ["po.change_brand"];
    render(<CombinationPicker options={options} value={logitech} onChange={() => {}}
                              permission="po.change_brand" ariaLabel="Brand" />);
    expect(screen.getAllByLabelText("Brand").length).toBeGreaterThan(0);
  });

  it("screens ask before drawing their brand section", () => {
    granted = ["receipt.change_brand"];
    expect(renderHook(() => useMayPickBrand("receipt.change_brand")).result.current).toBe(true);
    expect(renderHook(() => useMayPickBrand("po.change_brand")).result.current).toBe(false);
    expect(renderHook(() => useMayPickBrand(undefined)).result.current).toBe(true);
  });
});
