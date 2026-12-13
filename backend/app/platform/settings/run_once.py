"""Every stock step happens ONCE, however many times it is pressed (2026-12-13).

GRN Submit, inward QC Complete, Putaway Confirm, Issue from stock, outward QC Complete
and the receiving site's Acknowledge each did the same three things: read the
document, check "is it still pending?", do the work. The check was there; the LOCK
was not. Two presses arriving together — two storekeepers, one double-click, or a
browser re-sending a request whose answer was lost — both read "pending", and both
did the work: 10 phones received, 20 on the shelf.

The rule, in one place so a step cannot forget half of it:

    row = await lock_current(db, Model, row_id, label="Receipt")   # waits its turn
    await stop_if_done(db, row, done=row.status != DRAFT, ...)    # the second press
    ... the step ...

`lock_current` is `SELECT … FOR UPDATE` with `populate_existing`, and both halves
matter. The lock makes the second request WAIT for the first to commit. Reading the
row IN THE SAME locking statement is what makes it see the first one's result: MySQL's
default isolation is REPEATABLE READ, so a plain SELECT after the lock can still
answer from the snapshot this transaction took earlier — when the login was checked,
say — and report "pending" for a document committed as done a moment ago.

The second press is not an error to the person who made it. `AlreadyDoneError` names
the document, who did it and when, and says nothing was done twice; the screen shows
it as information and reloads (`ALREADY_DONE`, `frontend/src/shared/api/errors.ts`).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.platform.settings.models import AuditLog
from app.shared.time import to_ist


class AlreadyDoneError(ConflictError):
    """The step this request asked for has already been done — by an earlier press.

    A 409 so nothing that reads status codes changes meaning, with its own code so a
    screen can tell "somebody else changed this" from "this exact thing is done".
    """
    error_code = "ALREADY_DONE"


async def lock_current(db: AsyncSession, model, row_id: int, *, label: str,
                       lines: tuple = ()):
    """Lock one document row for this transaction and return its CURRENT values.

    Waits for any other transaction holding the row (up to MySQL's lock wait timeout,
    50 s by default — every step here finishes in a few). `populate_existing` rewrites
    a copy this session already holds, so every attribute read afterwards is the
    committed truth, not the snapshot.

    `lines` is `(LineModel, LineModel.parent_fk)` for a step whose arithmetic reads its
    lines — an acknowledgement caps what may be accepted by what each line already
    received, and a stale line lets the second press accept the same goods again. The
    lines are locked and refreshed the same way, header first (one order everywhere, so
    two steps can never wait on each other).
    """
    row = (await db.execute(
        select(model).where(model.id == row_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if row is None:
        raise NotFoundError(f"{label} {row_id} not found")
    if lines:
        line_model, parent_fk = lines
        await db.execute(
            select(line_model).where(parent_fk == row_id)
            .order_by(line_model.id)
            .with_for_update()
            .execution_options(populate_existing=True))
    return row


async def last_actor(db: AsyncSession, table: str, row_id: int) -> tuple[str | None, datetime | None]:
    """Who last changed this row, and when — off the audit trail every step writes.

    One indexed read (`entity_id` is indexed), only on the path that refuses a second
    press, so it costs nothing on the normal one.
    """
    found = (await db.execute(
        select(AuditLog.actor_name, AuditLog.created_at)
        .where(AuditLog.entity_type == table, AuditLog.entity_id == row_id)
        .order_by(AuditLog.id.desc()).limit(1)
    )).first()
    return (found[0], found[1]) if found else (None, None)


def _when(stamp: datetime | None) -> str | None:
    return stamp.strftime("%d %b %Y, %I:%M:%S %p") if stamp else None


async def stop_if_done(db: AsyncSession, row, *, done: bool, doc_no: str | None,
                       step_done: str, nothing_again: str) -> None:
    """Refuse a second press of a step that has already happened, in a sentence.

    `step_done` is the past tense of the step ("submitted", "confirmed"),
    `nothing_again` what was NOT repeated ("No stock was added again."). Both are
    written by the step, because only it knows what the person was worried about.
    """
    if not done:
        return
    who, when = await last_actor(db, row.__tablename__, row.id)
    stamp = _when(when or getattr(row, "updated_at", None))
    by = f" by {who}" if who else ""
    at = f" at {stamp}" if stamp else ""
    name = doc_no or "This document"
    raise AlreadyDoneError(
        f"{name} was already {step_done}{by}{at}. {nothing_again}",
        title=f"Already {step_done}",
    )


def stamp_second(value: datetime | None) -> datetime | None:
    """Compared to the second: MySQL DATETIME drops microseconds, the client's copy of
    the stamp may carry them, and a stale-save check that disagrees about the same
    instant refuses every save. An aware stamp (the client's ISO string) is brought to
    the naive IST every column stores first (`shared/time.py`)."""
    stamped = to_ist(value)
    return stamped.replace(microsecond=0) if stamped else None


async def assert_not_stale(db: AsyncSession, model, row_id: int, *,
                           expected: datetime | None, label: str,
                           number_col=None) -> None:
    """Refuse a save made from a copy of the document that is no longer the latest.

    Two people on one draft (or one person in two tabs): each save rewrote every line
    from its own copy, so the second undid the first without a word. The row is LOCKED
    first, so two saves queue instead of interleaving, and the later one is told who
    saved in between. `expected=None` keeps the old last-write-wins for a caller that
    does not send it.
    """
    found = (await db.execute(
        select(model.updated_at, number_col if number_col is not None else model.id)
        .where(model.id == row_id).with_for_update()
    )).first()
    if found is None:
        raise NotFoundError(f"{label} {row_id} not found")
    current = found[0]
    doc_no = found[1] if number_col is not None else None
    if expected is None or stamp_second(current) == stamp_second(expected):
        return
    who, _ = await last_actor(db, model.__tablename__, row_id)
    by = f" by {who}" if who else " from another window or by someone else"
    raise ConflictError(
        f"{doc_no or label} was saved again after you opened it{by} "
        f"(at {_when(stamp_second(current))}). Nothing of yours was saved. "
        "Reload to see the latest, then make your change again.",
        title="Changed by someone else",
    )
