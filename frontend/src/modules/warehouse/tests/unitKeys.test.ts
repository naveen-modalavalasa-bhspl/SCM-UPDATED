import { describe, expect, it } from "vitest";
import { packedTwice, unitKey, unitsElsewhere } from "../unitKeys";

const phone = (codes: string[]) => ({ item_id: 1, item_name: "Redmi Note 13", serial_numbers: codes });
const charger = (codes: string[]) => ({ item_id: 2, item_name: "Phone charger", serial_numbers: codes });

describe("units are named per item", () => {
  it("a phone and a charger both A1001 are two units, not one packed twice", () => {
    expect(packedTwice([{ items: [phone(["A1001"]), charger(["A1001"])] }])).toEqual([]);
  });

  it("the same phone in two cartons is still caught, and named", () => {
    expect(packedTwice([{ items: [phone(["A1001"])] }, { items: [phone(["a1001 "])] }]))
      .toEqual([{ code: "a1001 ", item: "Redmi Note 13" }]);
  });

  it("packing the phone's A1001 leaves the charger's A1001 free to pick", () => {
    const cartons = [{ items: [phone(["A1001"])] }, { items: [charger([])] }];
    const used = unitsElsewhere(cartons, (index) => index === 1);
    expect(used.has(unitKey(1, "A1001"))).toBe(true);
    expect(used.has(unitKey(2, "A1001"))).toBe(false);
  });

  it("ignores case and spaces, as the server does", () => {
    expect(unitKey(7, " Ab12 ")).toBe(unitKey(7, "aB12"));
  });
});
