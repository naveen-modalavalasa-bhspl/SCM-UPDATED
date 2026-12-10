import { describe, expect, it } from "vitest";
import {
  amountInWords, convertRate, invoiceTotals, looksLikeGstin, openingRate, panFromGstin, priceLine,
} from "../invoiceMath";

/** The paper bill the screen replaced (TR00309): qty, rate (tax in), taxable, CGST, total. */
const BILL: [number, number, number, number, number][] = [
  [2, 253.56, 482.97, 12.07, 507.12],
  [4, 230.63, 878.59, 21.96, 922.52],
  [3, 240.0, 685.71, 17.14, 720.0],
  [9, 199.8, 1712.57, 42.81, 1798.2],
  [2, 220.35, 419.71, 10.49, 440.7],
  [3, 202.96, 579.89, 14.5, 608.88],
];

const lines = (mode: "CGST_SGST" | "IGST" = "CGST_SGST") =>
  BILL.map(([q, r]) => priceLine(q, r, 5, { mode, inclusive: true }));

describe("invoiceMath — the same answers as the server, and as the paper bill", () => {
  it("prices every line of the bill", () => {
    lines().forEach((ln, i) => {
      const [, , taxable, cgst, total] = BILL[i];
      expect([ln.taxable, ln.cgst, ln.sgst, ln.total]).toEqual([taxable, cgst, cgst, total]);
    });
  });

  it("adds the footer up the bill's way", () => {
    const t = invoiceTotals(lines(), { mode: "CGST_SGST", discountPct: 5 });
    expect([t.subTotal, t.discount, t.gstTotal, t.netPayable]).toEqual([4997.42, 249.87, 226.07, 4747.55]);
    expect([t.itemCount, t.unitCount]).toEqual([6, 23]);
    const five = t.slabs.find((s) => s.rate === 5)!;
    expect([five.taxable, five.cgst, five.sgst]).toEqual([4521.48, 113.04, 113.04]);
    expect(t.slabs.map((s) => s.rate)).toEqual([0, 5, 12, 18, 28]);
  });

  it("shows the rate without tax and the tax, adding back to the rate", () => {
    for (const ln of lines()) expect(Math.round((ln.baseRate + ln.unitTax) * 100) / 100).toBe(ln.rate);
    expect([lines()[0].baseRate, lines()[0].unitTax]).toEqual([241.49, 12.07]);
  });

  it("puts IGST in one column without moving the money", () => {
    const igst = lines("IGST");
    expect([igst[0].igst, igst[0].cgst]).toEqual([24.15, 0]);
    expect(invoiceTotals(igst, { mode: "IGST", discountPct: 5 }).netPayable).toBe(4747.55);
  });

  it("adds tax on top when the rate excludes it", () => {
    const ln = priceLine(2, 253.56, 5, { mode: "CGST_SGST", inclusive: false });
    expect([ln.taxable, ln.cgst, ln.total]).toEqual([507.12, 12.68, 532.48]);
  });

  it("rounds to the rupee when asked, after the adjustment", () => {
    const t = invoiceTotals(
      [priceLine(1, 118, 18, { mode: "CGST_SGST", inclusive: true }),
        priceLine(2, 112, 12, { mode: "CGST_SGST", inclusive: true })],
      { mode: "CGST_SGST", adjust: -0.3, roundOff: true });
    expect([t.netPayable, t.rounding, t.gstTotal]).toEqual([342, 0.3, 42]);
  });

  it("converts rates when the tax-included switch flips, keeping the money", () => {
    expect(openingRate(241.49, 5, true)).toBe(253.56);
    expect(convertRate(253.56, 5, false)).toBe(241.49);
    expect(convertRate(241.49, 5, true)).toBe(253.56);
  });

  it("writes the amount the Indian way", () => {
    expect(amountInWords(4747.55)).toBe("Four Thousand Seven Hundred Forty Seven Rupees Fifty Five Paise Only");
    expect(amountInWords(1250000.05)).toBe("Twelve Lakh Fifty Thousand Rupees Five Paise Only");
    expect(amountInWords(100)).toBe("One Hundred Rupees Only");
  });

  it("reads the PAN out of a GSTIN and recognises one", () => {
    expect(panFromGstin("37AADCB5486B1ZR")).toBe("AADCB5486B");
    expect(looksLikeGstin("37AADCB5486B1ZR")).toBe(true);
    expect(looksLikeGstin("37AADCB")).toBe(false);
  });
});
