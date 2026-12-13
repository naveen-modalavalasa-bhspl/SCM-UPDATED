import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

let granted: string[] = [];
vi.mock("@/shared/auth/AuthContext", () => ({
  useAuth: () => ({ can: (code: string) => granted.includes(code) }),
}));

import { CombinationPicker } from "./index";

const options = [
  { id: 1, item_id: 42, label: "Logitech", is_active: true, brand_id: 7, brand_name: "Logitech" },
  { id: 2, item_id: 42, label: "Dell", is_active: true, brand_id: 9, brand_name: "Dell" },
];
const logitech = { brand_id: 7, brand_name: "Logitech", combination_any: false };

describe("the brand picker follows the document's brand permission (2026-12-13)", () => {
  it("without it, shows the carried brand locked and says why", () => {
    granted = ["po.create"];
    render(<CombinationPicker options={options} value={logitech} onChange={() => {}}
                              permission="po.change_brand" />);
    const fixed = screen.getByLabelText(/Brand fixed: Logitech/);
    expect(fixed.getAttribute("title")).toContain("may not change the brand on a purchase order");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("with it, is the ordinary picker", () => {
    granted = ["po.change_brand"];
    render(<CombinationPicker options={options} value={logitech} onChange={() => {}}
                              permission="po.change_brand" ariaLabel="Brand" />);
    expect(screen.queryByLabelText(/Brand fixed/)).toBeNull();
    expect(screen.getAllByLabelText("Brand").length).toBeGreaterThan(0);
  });

  it("an indent without the right asks for Any brand", () => {
    granted = [];
    render(<CombinationPicker options={options} value={{ combination_any: true }} allowAny
                              onChange={() => {}} permission="indent.pick_brand" />);
    expect(screen.getByLabelText(/Brand fixed: Any brand/)).toBeTruthy();
  });
});
