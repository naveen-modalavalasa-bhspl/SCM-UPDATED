/**
 * The arithmetic of an issue invoice — the live preview while the form is typed in.
 *
 * Mirrors `backend/app/modules/warehouse/invoice_math.py` line for line; the SERVER's
 * figures are the ones saved and printed, and the screen swaps to them on every save.
 * Both are tested against the paper bill they replaced (TR00309, NET PAYABLE 4747.55):
 *
 *  - Rate may include tax: Total = qty × rate, Taxable = Total / (1 + GST%).
 *  - Each tax is worked off the UNROUNDED taxable amount and rounded once.
 *  - The discount comes off the SubTotal, tax included; the slab summary states
 *    taxable value and GST after it.
 */

export type TaxMode = "CGST_SGST" | "IGST";

export const STANDARD_SLABS = [0, 5, 12, 18, 28];

/** Half-up to the paisa, as the server's ROUND_HALF_UP. The nudge absorbs binary
 *  noise (1.005 is 1.00499999… in a double). */
export function money(value: number): number {
  if (!Number.isFinite(value)) return 0;
  const sign = value < 0 ? -1 : 1;
  return (sign * Math.round(Math.abs(value) * 100 + 1e-7)) / 100;
}

export function splitRates(gst: number, mode: TaxMode) {
  return mode === "IGST"
    ? { cgst: 0, sgst: 0, igst: gst }
    : { cgst: gst / 2, sgst: gst / 2, igst: 0 };
}

export interface PricedLine {
  qty: number;
  rate: number;
  gst: number;
  baseRate: number;   // one unit without tax
  unitTax: number;    // tax on one unit
  taxable: number;
  cgstPct: number; cgst: number;
  sgstPct: number; sgst: number;
  igstPct: number; igst: number;
  total: number;
}

export function priceLine(
  qty: number, rate: number, gst: number,
  { mode, inclusive }: { mode: TaxMode; inclusive: boolean },
): PricedLine {
  const factor = 1 + gst / 100;
  const pct = splitRates(gst, mode);
  const rawTaxable = inclusive ? (qty * rate) / factor : qty * rate;
  const base = inclusive ? rate / factor : rate;
  const cgst = money((rawTaxable * pct.cgst) / 100);
  const sgst = money((rawTaxable * pct.sgst) / 100);
  const igst = money((rawTaxable * pct.igst) / 100);
  const taxable = money(rawTaxable);
  const total = inclusive ? money(qty * rate) : money(taxable + cgst + sgst + igst);
  const unitTax = inclusive ? money(money(rate) - money(base)) : money((base * gst) / 100);
  return {
    qty, rate, gst, baseRate: money(base), unitTax, taxable,
    cgstPct: pct.cgst, cgst, sgstPct: pct.sgst, sgst, igstPct: pct.igst, igst, total,
  };
}

export interface Slab { rate: number; taxable: number; cgst: number; sgst: number; igst: number }

export interface InvoiceTotals {
  itemCount: number;
  unitCount: number;
  subTotal: number;
  discount: number;
  taxableTotal: number;
  gstTotal: number;
  adjust: number;
  rounding: number;
  netPayable: number;
  slabs: Slab[];
}

export function invoiceTotals(
  lines: PricedLine[],
  { mode, discountPct = 0, adjust = 0, roundOff = false }:
    { mode: TaxMode; discountPct?: number; adjust?: number; roundOff?: boolean },
): InvoiceTotals {
  const keep = 1 - discountPct / 100;
  const subTotal = lines.reduce((sum, ln) => sum + ln.total, 0);
  const discount = money((subTotal * discountPct) / 100);

  const byRate = new Map<number, number>();
  for (const ln of lines) byRate.set(ln.gst, (byRate.get(ln.gst) ?? 0) + ln.total);
  for (const rate of STANDARD_SLABS) if (!byRate.has(rate)) byRate.set(rate, 0);

  let rawTaxableAll = 0;
  const slabs = [...byRate.keys()].sort((a, b) => a - b).map((rate) => {
    const rawTaxable = (byRate.get(rate)! * keep) / (1 + rate / 100);
    rawTaxableAll += rawTaxable;
    const pct = splitRates(rate, mode);
    return {
      rate,
      taxable: money(rawTaxable),
      cgst: money((rawTaxable * pct.cgst) / 100),
      sgst: money((rawTaxable * pct.sgst) / 100),
      igst: money((rawTaxable * pct.igst) / 100),
    };
  });

  const afterDiscount = subTotal - discount;
  const beforeRound = afterDiscount + money(adjust);
  const rounding = roundOff ? Math.round(beforeRound) - beforeRound : 0;
  return {
    itemCount: lines.length,
    unitCount: lines.reduce((sum, ln) => sum + ln.qty, 0),
    subTotal: money(subTotal),
    discount,
    taxableTotal: money(rawTaxableAll),
    gstTotal: money(afterDiscount - rawTaxableAll),
    adjust: money(adjust),
    rounding: money(rounding),
    netPayable: money(beforeRound + rounding),
    slabs,
  };
}

/** The rate a line opens on: the batch's rate (without tax), with tax added when the
 *  invoice states tax-inclusive rates. */
export const openingRate = (baseRate: number, gst: number, inclusive: boolean) =>
  inclusive ? money(baseRate * (1 + gst / 100)) : money(baseRate);

/** Switching "Rate includes tax" keeps the MONEY where it was: every rate is
 *  converted, so the totals do not jump. */
export const convertRate = (rate: number, gst: number, toInclusive: boolean) =>
  toInclusive ? money(rate * (1 + gst / 100)) : money(rate / (1 + gst / 100));

// ---------------------------------------------------------------------------
// Amount in words, the Indian way (lakh, crore) — as the server prints it.
// ---------------------------------------------------------------------------

const ONES = "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen".split(" ");
const TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split(" ");

const belowHundred = (n: number) =>
  n < 20 ? ONES[n] : TENS[Math.floor(n / 10)] + (n % 10 ? ` ${ONES[n % 10]}` : "");

function belowThousand(n: number) {
  const parts: string[] = [];
  if (n >= 100) parts.push(`${ONES[Math.floor(n / 100)]} Hundred`);
  if (n % 100) parts.push(belowHundred(n % 100));
  return parts.join(" ");
}

function integerWords(n: number): string {
  if (n === 0) return "Zero";
  const parts: string[] = [];
  for (const [size, name] of [[10_000_000, "Crore"], [100_000, "Lakh"], [1_000, "Thousand"]] as const) {
    if (n >= size) {
      parts.push(`${integerWords(Math.floor(n / size))} ${name}`);
      n %= size;
    }
  }
  if (n) parts.push(belowThousand(n));
  return parts.join(" ");
}

export function amountInWords(amount: number): string {
  const value = money(amount);
  const negative = value < 0;
  const abs = Math.abs(value);
  const rupees = Math.floor(abs + 1e-9);
  const paise = Math.round((abs - rupees) * 100);
  let words = `${integerWords(rupees)} Rupees`;
  if (paise) words += ` ${belowHundred(paise)} Paise`;
  return `${negative ? "Minus " : ""}${words} Only`;
}

/** "5" / "2.5" — a percentage as printed, never "5.000". */
export const pctText = (value: number | string | null | undefined) => {
  const n = Number(value ?? 0);
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(3)));
};

/** Indian grouping, two decimals: 4,747.55 */
export const inr = (value: number | string | null | undefined) =>
  Number(value ?? 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** A GSTIN carries the PAN at characters 3–12. */
export const panFromGstin = (gstin?: string | null) => {
  const g = (gstin ?? "").trim().toUpperCase();
  return g.length === 15 ? g.slice(2, 12) : "";
};

/** 15 characters: 2-digit state, PAN, entity, Z, check. Loose on purpose — a warning,
 *  never a refusal. */
export const looksLikeGstin = (gstin?: string | null) =>
  /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]$/.test((gstin ?? "").trim().toUpperCase());
