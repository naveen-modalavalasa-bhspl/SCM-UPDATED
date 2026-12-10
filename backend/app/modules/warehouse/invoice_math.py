"""The arithmetic of an issue invoice (2026-12-10). Pure — no database, no I/O.

Mirrored line for line by `frontend/src/modules/warehouse/invoiceMath.ts`, which
draws the live preview; the SERVER's answer is the one stored and printed. Both are
tested against the paper bill they replaced (TR00309: NET PAYABLE 4747.55).

How that bill counts, and therefore how this does:

* **Rate may include tax** (`rate_includes_tax`, on by default, as on the bill).
  Then `Total Amt = qty x rate` and `Taxable Amt = Total / (1 + GST%)`; otherwise
  `Taxable = qty x rate` and `Total = Taxable + tax`.
* **Each tax is worked off the UNROUNDED taxable amount** and rounded once:
  878.5904 x 2.5% = 21.9648 -> 21.96. Rounding the taxable first gives 21.97,
  which is not what the bill says.
* **The discount comes off the SubTotal, tax included** (4997.42 - 5% = 4747.55),
  and the slab summary states taxable value and GST AFTER it, again from unrounded
  figures: 4997.42 / 1.05 x 0.95 = 4521.475 -> 4521.48; GST Amt is what is left
  of the discounted total, 226.07 (not 113.04 + 113.04 = 226.08).
* NET PAYABLE = SubTotal - discount + (-/+) adjust + rounding (to the rupee, when
  switched on).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

CGST_SGST = "CGST_SGST"
IGST = "IGST"
#: The rows the printed summary always carries, even at zero.
STANDARD_SLABS = (Decimal("0"), Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28"))

_CENT = Decimal("0.01")
_HUNDRED = Decimal("100")


def d(value) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return value if isinstance(value, Decimal) else Decimal(str(value))


def money(value) -> Decimal:
    return d(value).quantize(_CENT, rounding=ROUND_HALF_UP)


def split_rates(gst_pct, tax_mode: str) -> tuple[Decimal, Decimal, Decimal]:
    """(cgst%, sgst%, igst%) for one GST rate: half and half, or all of it."""
    gst = d(gst_pct)
    if tax_mode == IGST:
        return Decimal("0"), Decimal("0"), gst
    half = gst / 2
    return half, half, Decimal("0")


@dataclass
class LineIn:
    qty: Decimal
    rate: Decimal
    gst_pct: Decimal


@dataclass
class LineOut:
    qty: Decimal
    rate: Decimal
    gst_pct: Decimal
    base_rate: Decimal        # one unit WITHOUT tax, for "241.49 + 12.07 tax"
    unit_tax: Decimal         # the tax on one unit
    taxable_amt: Decimal
    cgst_pct: Decimal
    cgst_amt: Decimal
    sgst_pct: Decimal
    sgst_amt: Decimal
    igst_pct: Decimal
    igst_amt: Decimal
    total_amt: Decimal
    raw_taxable: Decimal = field(repr=False, default=Decimal("0"))
    raw_total: Decimal = field(repr=False, default=Decimal("0"))


def price_line(line: LineIn, *, tax_mode: str, rate_includes_tax: bool) -> LineOut:
    qty, rate, gst = d(line.qty), d(line.rate), d(line.gst_pct)
    factor = 1 + gst / _HUNDRED
    cgst_pct, sgst_pct, igst_pct = split_rates(gst, tax_mode)
    if rate_includes_tax:
        raw_total = qty * rate
        raw_taxable = raw_total / factor
        base_rate = rate / factor
    else:
        raw_taxable = qty * rate
        base_rate = rate
    cgst = money(raw_taxable * cgst_pct / _HUNDRED)
    sgst = money(raw_taxable * sgst_pct / _HUNDRED)
    igst = money(raw_taxable * igst_pct / _HUNDRED)
    taxable = money(raw_taxable)
    if rate_includes_tax:
        total = money(raw_total)
    else:
        total = taxable + cgst + sgst + igst
        raw_total = raw_taxable * factor
    # "241.49 + 12.07 tax" must add back up to the 253.56 typed, so on an inclusive
    # rate the tax is the difference, never separately rounded.
    unit_tax = (money(rate) - money(base_rate)) if rate_includes_tax \
        else money(base_rate * gst / _HUNDRED)
    return LineOut(
        qty=qty, rate=rate, gst_pct=gst,
        base_rate=money(base_rate), unit_tax=unit_tax,
        taxable_amt=taxable, cgst_pct=cgst_pct, cgst_amt=cgst,
        sgst_pct=sgst_pct, sgst_amt=sgst, igst_pct=igst_pct, igst_amt=igst,
        total_amt=total, raw_taxable=raw_taxable, raw_total=raw_total,
    )


@dataclass
class Totals:
    item_count: int
    unit_count: Decimal
    sub_total: Decimal
    discount_amt: Decimal
    taxable_total: Decimal
    gst_total: Decimal
    adjust_amt: Decimal
    rounding_amt: Decimal
    net_payable: Decimal
    slabs: list[dict]


def totals(lines: list[LineOut], *, tax_mode: str, discount_pct=0, adjust_amt=0,
           round_off: bool = False) -> Totals:
    keep = Decimal("1") - d(discount_pct) / _HUNDRED
    sub_total = sum((ln.total_amt for ln in lines), Decimal("0"))
    discount_amt = money(sub_total * d(discount_pct) / _HUNDRED)

    by_rate: dict[Decimal, Decimal] = {}
    for ln in lines:
        key = ln.gst_pct.normalize() if ln.gst_pct else Decimal("0")
        by_rate[key] = by_rate.get(key, Decimal("0")) + ln.total_amt
    for rate in STANDARD_SLABS:
        by_rate.setdefault(rate, Decimal("0"))

    slabs: list[dict] = []
    raw_taxable_all = Decimal("0")
    for rate in sorted(by_rate):
        after = by_rate[rate] * keep
        raw_taxable = after / (1 + rate / _HUNDRED)
        raw_taxable_all += raw_taxable
        cgst_pct, sgst_pct, igst_pct = split_rates(rate, tax_mode)
        slabs.append({
            "rate": rate,
            "taxable": money(raw_taxable),
            "cgst": money(raw_taxable * cgst_pct / _HUNDRED),
            "sgst": money(raw_taxable * sgst_pct / _HUNDRED),
            "igst": money(raw_taxable * igst_pct / _HUNDRED),
        })

    taxable_total = money(raw_taxable_all)
    after_discount = sub_total - discount_amt
    gst_total = money(after_discount - raw_taxable_all)
    before_round = after_discount + money(adjust_amt)
    rounding = (before_round.quantize(Decimal("1"), rounding=ROUND_HALF_UP) - before_round
                if round_off else Decimal("0"))
    return Totals(
        item_count=len(lines),
        unit_count=sum((ln.qty for ln in lines), Decimal("0")),
        sub_total=money(sub_total), discount_amt=discount_amt,
        taxable_total=taxable_total, gst_total=gst_total,
        adjust_amt=money(adjust_amt), rounding_amt=money(rounding),
        net_payable=money(before_round + rounding), slabs=slabs,
    )


# --------------------------------------------------------------------------- #
# Amount in words, Indian system ("Four Thousand Seven Hundred Forty Seven Rupees
# Fifty Five Paise Only") — lakh and crore, as every Indian invoice reads.
# --------------------------------------------------------------------------- #

_ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen "
         "Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen").split()
_TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_hundred(n: int) -> str:
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens] + (f" {_ONES[ones]}" if ones else "")


def _below_thousand(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(f"{_ONES[hundreds]} Hundred")
    if rest:
        parts.append(_below_hundred(rest))
    return " ".join(parts)


def _integer_words(n: int) -> str:
    if n == 0:
        return "Zero"
    parts = []
    for size, name in ((10_000_000, "Crore"), (100_000, "Lakh"), (1_000, "Thousand")):
        if n >= size:
            count, n = divmod(n, size)
            parts.append(f"{_integer_words(count)} {name}")
    if n:
        parts.append(_below_thousand(n))
    return " ".join(parts)


def amount_in_words(amount) -> str:
    value = money(amount)
    negative = value < 0
    value = abs(value)
    rupees = int(value)
    paise = int((value - rupees) * 100)
    words = f"{_integer_words(rupees)} Rupees"
    if paise:
        words += f" {_below_hundred(paise)} Paise"
    return ("Minus " if negative else "") + words + " Only"
