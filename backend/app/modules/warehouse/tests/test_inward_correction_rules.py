"""The two rules an inward correction rests on, tested without a database.

`adjustable_qty` — how much one inward line can still give back — and `spread` — how a
quantity is laid over the lots the stock sits in. Everything else in
`warehouse/inward_correction.py` is plumbing around these two.
"""
from decimal import Decimal

from app.modules.warehouse.inward_correction import adjustable_qty, spread


def D(x):
    return Decimal(str(x))


# --- adjustable_qty ---------------------------------------------------------

def test_a_line_can_give_back_what_it_booked_when_all_of_it_is_still_on_the_shelf():
    assert adjustable_qty(100, 0, 100) == D(100)


def test_goods_already_issued_cannot_be_given_back():
    # Booked 100, 70 went out, 30 is still there: only the 30 is the inward's to give back.
    assert adjustable_qty(100, 0, 30) == D(30)


def test_a_shelf_holding_more_than_the_line_does_not_raise_what_it_can_give_back():
    # The pool is shared with other inwards of the same item and batch.
    assert adjustable_qty(40, 0, 500) == D(40)


def test_a_correction_waiting_for_approval_is_a_claim_on_the_line():
    assert adjustable_qty(100, 25, 100) == D(75)


def test_an_empty_shelf_leaves_nothing_to_give_back():
    assert adjustable_qty(100, 0, 0) == D(0)


def test_it_is_never_negative():
    assert adjustable_qty(10, 30, 100) == D(0)
    assert adjustable_qty(0, 0, 100) == D(0)


# --- spread -----------------------------------------------------------------

def lot(bin_id, qty):
    return {"bin_id": bin_id, "system_qty": qty}


def test_the_bin_the_inward_was_put_away_to_is_drawn_first():
    lots = [lot(1, 50), lot(2, 50), lot(3, 50)]
    assert spread(30, lots, prefer_bin_id=2) == [D(0), D(30), D(0)]


def test_with_no_preference_the_lot_holding_most_comes_first():
    lots = [lot(1, 10), lot(2, 80), lot(3, 40)]
    assert spread(50, lots) == [D(0), D(50), D(0)]


def test_a_quantity_larger_than_one_lot_runs_on_into_the_next():
    lots = [lot(1, 30), lot(2, 100)]
    assert spread(60, lots, prefer_bin_id=1) == [D(30), D(30)]


def test_a_lot_is_never_asked_for_more_than_it_holds():
    lots = [lot(1, 10), lot(2, 5)]
    assert spread(100, lots) == [D(10), D(5)]


def test_the_allocation_never_exceeds_what_was_asked_for():
    lots = [lot(1, 40), lot(2, 40), lot(3, 40)]
    assert sum(spread(70, lots, prefer_bin_id=3)) == D(70)


def test_asking_for_nothing_takes_nothing_and_no_lots_is_fine():
    assert spread(0, [lot(1, 10)]) == [D(0)]
    assert spread(10, []) == []


def test_equal_lots_keep_their_order_so_a_plan_is_repeatable():
    lots = [lot(1, 20), lot(2, 20)]
    assert spread(10, lots) == [D(10), D(0)]
    assert spread(10, lots) == spread(10, lots)
