import { fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { Combobox, DRAW_STEP, FIRST_DRAW, filterComboOptions, type ComboOption } from "./Combobox";

const many = (n: number): ComboOption<number>[] =>
  Array.from({ length: n }, (_, i) => ({
    value: i + 1,
    label: `IT-${String(i + 1).padStart(4, "0")} — Item ${i + 1}`,
    code: `IT-${String(i + 1).padStart(4, "0")}`,
    name: `Item ${i + 1}`,
    hint: i % 2 ? "nos · Consumables" : "ml · Reagents",
  }));

function Controlled(props: Partial<Parameters<typeof Combobox<number>>[0]> & { options: ComboOption<number>[] }) {
  const [value, setValue] = useState<number | "">("");
  return <Combobox<number> value={value} onChange={setValue} {...props} />;
}

describe("Combobox", () => {
  it("searches the hint as well as the label", () => {
    const options = many(4);
    expect(filterComboOptions(options, "reagents").map((o) => o.value)).toEqual([1, 3]);
    expect(filterComboOptions(options, "it-0002").map((o) => o.value)).toEqual([2]);
  });

  it("matches every typed word, in any order", () => {
    const options = many(4);
    expect(filterComboOptions(options, "reagents item 3").map((o) => o.value)).toEqual([3]);
    expect(filterComboOptions(options, "3 reagents").map((o) => o.value)).toEqual([3]);
    expect(filterComboOptions(options, "reagents nos")).toEqual([]);
  });

  it("shows skeleton rows, not an empty list, while loading", () => {
    render(<Combobox<number> value="" onChange={vi.fn()} options={[]} isLoading />);
    const input = screen.getByRole("combobox", { name: "Item" });
    expect(input).toHaveAttribute("placeholder", "Loading items…");
    fireEvent.focus(input);
    const list = screen.getByRole("listbox");
    expect(list.querySelectorAll(".animate-pulse").length).toBeGreaterThan(0);
    expect(within(list).queryByText(/No items/)).not.toBeInTheDocument();
  });

  it("draws the first batch, says how many there are, and draws more on scroll", () => {
    render(<Controlled options={many(500)} />);
    fireEvent.focus(screen.getByRole("combobox", { name: "Item" }));
    expect(screen.getAllByRole("option")).toHaveLength(FIRST_DRAW);
    expect(screen.getByText(/Showing 60 of 500 items/)).toBeInTheDocument();

    const list = screen.getByRole("listbox");
    Object.defineProperty(list, "scrollHeight", { value: 2000, configurable: true });
    Object.defineProperty(list, "clientHeight", { value: 300, configurable: true });
    list.scrollTop = 1700;
    fireEvent.scroll(list);
    expect(screen.getAllByRole("option")).toHaveLength(FIRST_DRAW + DRAW_STEP);
  });

  it("finds a row far past the first batch by typing", () => {
    render(<Controlled options={many(5000)} />);
    const input = screen.getByRole("combobox", { name: "Item" });
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "IT-4999" } });
    expect(screen.getByRole("option", { name: /Item 4999/ })).toBeInTheDocument();
    expect(screen.getByText("1 item match")).toBeInTheDocument();
  });

  it("highlights what was typed", () => {
    render(<Controlled options={many(3)} />);
    const input = screen.getByRole("combobox", { name: "Item" });
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "item 2" } });
    const marks = [...screen.getByRole("option", { name: /Item 2/ }).querySelectorAll("mark")]
      .map((mark) => mark.textContent);
    // Each typed word is marked on its own — in the name, and in the code chip
    // ("IT-0002") where it occurs there too.
    expect(marks).toEqual(expect.arrayContaining(["Item", "2"]));
    expect(marks).not.toContain("Item 2");
  });

  it("is driven by the keyboard", () => {
    const onChange = vi.fn();
    render(<Combobox<number> value="" onChange={onChange} options={many(5)} />);
    const input = screen.getByRole("combobox", { name: "Item" });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input.getAttribute("aria-activedescendant")).toMatch(/-opt-2$/);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).toHaveBeenCalledWith(3);
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(input).toHaveAttribute("aria-expanded", "false");
  });

  it("says why a row is disabled and routes the press", () => {
    const onDisabledSelect = vi.fn();
    const options = many(2).map((o) => o.value === 2
      ? { ...o, isDisabled: true, disabledReason: "Already on line 1" } : o);
    render(<Combobox<number> value="" onChange={vi.fn()} options={options}
                              onDisabledSelect={onDisabledSelect} />);
    fireEvent.focus(screen.getByRole("combobox", { name: "Item" }));
    expect(screen.getByText("Already on line 1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("option", { name: /Item 2/ }));
    expect(onDisabledSelect).toHaveBeenCalledWith(2);
  });

  it("says when the server cut the list", () => {
    render(<Combobox<number> value="" onChange={vi.fn()} options={many(3)} truncatedAt={1000} />);
    fireEvent.focus(screen.getByRole("combobox", { name: "Item" }));
    expect(screen.getByText(/More than 1,000 items — type to search the rest/)).toBeInTheDocument();
  });

  it("offers Retry when the list failed to load", () => {
    const onRetry = vi.fn();
    render(<Combobox<number> value="" onChange={vi.fn()} options={[]}
                              loadError={new Error("down")} onRetry={onRetry} />);
    fireEvent.focus(screen.getByRole("combobox", { name: "Item" }));
    expect(screen.getByText(/Couldn’t load the items/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
    expect(onRetry).toHaveBeenCalled();
  });

  it("keeps the chosen option drawn even when it sits past the first batch", () => {
    render(<Combobox<number> value={450} onChange={vi.fn()} options={many(500)} />);
    const input = screen.getByRole("combobox", { name: "Item" });
    expect(input).toHaveValue("IT-0450 — Item 450");
    fireEvent.focus(input);
    expect(screen.getByRole("option", { name: /Item 450/ })).toHaveAttribute("aria-selected", "true");
  });
});
