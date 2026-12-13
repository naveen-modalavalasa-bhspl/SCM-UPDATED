"""One press, one answer — the browser re-sending a request runs nothing twice
(2026-12-13).

`run_once.py` makes two DIFFERENT requests for the same step queue and the second one
stop. This covers the other way a step is asked for twice: the SAME request sent again.
A warehouse tablet on 4G presses Confirm, the server shelves the goods, and the answer
is lost on the way back; the screen (`shared/api/client.ts`) re-sends it once. Without
this the re-send is just another press — refused by the lock as "already confirmed",
which is safe but tells the storekeeper their own press failed.

With it, every press of a stock-step button carries an `Idempotency-Key` header that
the screen makes fresh per press. The first request with a key runs and its answer is
kept for a day; the same key again gets that answer back, marked `Idempotent-Replay`,
and nothing runs. A key still RUNNING answers 409 "still being processed".

Only the paths in `RUN_ONCE_PATHS` are tracked — the steps that move stock. Every
other write ignores the header, so this costs two small writes per stock step and
nothing anywhere else. Its own session, never the request's: the request may roll
back, and the record of the press must survive that.

Nothing here may fail a request. If the table cannot be reached the press runs exactly
as it would have without a key — the row lock still stands behind it.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.platform.settings.models import PressRecord
from app.shared.enums import PressState
from app.shared.time import now

logger = logging.getLogger(__name__)

HEADER = "idempotency-key"
KEEP_FOR = timedelta(hours=24)

#: The steps that move stock or decide on goods. Anchored, POST only.
RUN_ONCE_PATHS = tuple(re.compile(p) for p in (
    r"^/api/warehouse/receipts/\d+/submit$",
    r"^/api/warehouse/inspections/\d+/complete$",
    r"^/api/warehouse/putaways/\d+/confirm$",
    r"^/api/warehouse/issues/\d+/issue$",
    r"^/api/warehouse/issues/\d+/issue-split$",
    r"^/api/warehouse/issues/post-batch$",
    r"^/api/warehouse/outbound-inspections/\d+/complete$",
    r"^/api/warehouse/dispatches/\d+/acknowledge$",
    r"^/api/warehouse/acknowledgements/direct-issues/\d+/acknowledge$",
    r"^/api/indents/\d+/acknowledge$",
))

_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,80}$")


def tracks(method: str, path: str) -> bool:
    return method == "POST" and any(p.match(path) for p in RUN_ONCE_PATHS)


def _fingerprint(request: Request) -> str:
    caller = request.headers.get("authorization", "")
    raw = f"{request.method} {request.url.path} {caller}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _session_factory(request: Request):
    """The app's own sessions, or whatever a test installed on `app.state`."""
    factory = getattr(request.app.state, "press_session_factory", None)
    if factory is not None:
        return factory
    from app.core.database import SessionLocal
    return SessionLocal


async def _claim(factory, key: str, fingerprint: str) -> PressRecord | None:
    """Write the RUNNING row. None when this key is new; the existing row otherwise."""
    async with factory() as db:
        db.add(PressRecord(press_key=key, fingerprint=fingerprint,
                           state=PressState.RUNNING.value, created_at=now()))
        try:
            await db.commit()
            return None
        except IntegrityError:
            await db.rollback()
        return (await db.execute(
            select(PressRecord).where(PressRecord.press_key == key))).scalar_one_or_none()


async def _finish(factory, key: str, response_status: int, content_type: str | None,
                  body: bytes) -> None:
    async with factory() as db:
        row = (await db.execute(
            select(PressRecord).where(PressRecord.press_key == key))).scalar_one_or_none()
        if row is None:
            return
        if response_status >= 500:
            # A crash is not an answer worth keeping: let the same press try again.
            await db.delete(row)
        else:
            row.state = PressState.DONE.value
            row.status_code = response_status
            row.content_type = content_type
            row.body = body.decode("utf-8", errors="replace")
        # Housekeeping, bounded: yesterday's presses are nobody's business today.
        await db.execute(delete(PressRecord)
                         .where(PressRecord.created_at < now() - KEEP_FOR)
                         .execution_options(synchronize_session=False))
        await db.commit()


async def _forget(factory, key: str) -> None:
    async with factory() as db:
        await db.execute(delete(PressRecord).where(PressRecord.press_key == key))
        await db.commit()


def _replay(row: PressRecord) -> Response:
    return Response(content=(row.body or "").encode("utf-8"),
                    status_code=row.status_code or 200,
                    media_type=row.content_type or "application/json",
                    headers={"Idempotent-Replay": "true"})


async def press_once(request: Request, call_next):
    """HTTP middleware — see the module docstring."""
    key = request.headers.get(HEADER)
    if not key or not tracks(request.method, request.url.path):
        return await call_next(request)
    if not _KEY_RE.match(key):
        return await call_next(request)   # a malformed key is just no key

    factory = _session_factory(request)
    fingerprint = _fingerprint(request)
    try:
        existing = await _claim(factory, key, fingerprint)
    except Exception:   # noqa: BLE001 -- the table is a convenience, never a gate
        logger.exception("press_once: could not record press %s; running it anyway", key)
        return await call_next(request)

    if existing is not None:
        if existing.fingerprint != fingerprint:
            return JSONResponse(status_code=422, content={
                "success": False, "error_code": "PRESS_KEY_REUSED",
                "title": "Press again",
                "error": "This request could not be matched to the button it came from. "
                         "Reload the page and press the button again."})
        if existing.state == PressState.DONE.value:
            return _replay(existing)
        return JSONResponse(status_code=409, content={
            "success": False, "error_code": "ALREADY_RUNNING",
            "title": "Still working on it",
            "error": "This press is still being processed. Wait a few seconds, then "
                     "reload the page to see the result."})

    try:
        response = await call_next(request)
    except Exception:
        await _safe(_forget(factory, key))
        raise
    body = b"".join([chunk async for chunk in response.body_iterator])
    await _safe(_finish(factory, key, response.status_code,
                        response.headers.get("content-type"), body))
    return Response(content=body, status_code=response.status_code,
                    headers=dict(response.headers), media_type=response.media_type)


async def _safe(work) -> None:
    try:
        await work
    except Exception:   # noqa: BLE001 -- the answer has been computed; deliver it
        logger.exception("press_once: bookkeeping failed")
