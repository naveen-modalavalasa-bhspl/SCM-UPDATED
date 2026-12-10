"""Bounded dropdown lookups that SAY when they were cut (2026-12-10).

A lookup route answers a dropdown with a plain list and a ceiling (`LOOKUP_LIMIT`,
`.limit(5000)`): a picker cannot page, and an unbounded list of documents would ship
the whole table. The defect was never the ceiling — it was that the ceiling was
SILENT. Row 1,001 simply was not there, and a screen that opens a dropdown without a
search term had no way to tell "this is everything" from "this is the first 1,000".

So every capped lookup now asks for one row MORE than it serves (`limit + 1`, never a
COUNT — several of these sit on tables of hundreds of thousands of rows) and passes
the result through `cap()`. When the extra row came back, `cap()` drops it and notes
the cut for this request; `LookupTruncationMiddleware` then answers with

    X-Result-Truncated: true
    X-Result-Limit: <the ceiling>

The BODY is unchanged — every existing caller keeps reading the same list — and the
shared frontend reader (`shared/api/lookup.ts`) turns the headers into the
"Showing 1,000 — keep typing to narrow" line under the dropdown.

How the note reaches the middleware: the middleware puts a fresh dict into a
ContextVar before the app runs. The endpoint (in this task or a child task, which
copies the context) gets the SAME dict object, and `cap()` writes into it. Mutating
the object, never re-setting the var, is what makes it visible on the way out.
"""
from __future__ import annotations

from collections.abc import Iterable
from contextvars import ContextVar
from typing import TypeVar

T = TypeVar("T")

TRUNCATED_HEADER = "X-Result-Truncated"
LIMIT_HEADER = "X-Result-Limit"
EXPOSED_HEADERS = [TRUNCATED_HEADER, LIMIT_HEADER]

_note: ContextVar[dict | None] = ContextVar("lookup_truncation_note", default=None)


def note_truncated(limit: int) -> None:
    """Record that this request's answer was cut at `limit` rows. Outside a request
    (a script, a test calling the service directly) there is nowhere to record it,
    and that is fine: the rows are still cut."""
    holder = _note.get()
    if holder is None:
        return
    previous = holder.get("limit")
    holder["limit"] = limit if previous is None else min(previous, limit)


def cap(rows: Iterable[T], limit: int) -> list[T]:
    """The first `limit` rows. The query must have asked for `limit + 1`: the extra
    row is the only evidence that more exist."""
    out = list(rows)
    if len(out) > limit:
        note_truncated(limit)
        return out[:limit]
    return out


def was_truncated() -> int | None:
    """The ceiling this request was cut at, or None. For tests."""
    holder = _note.get()
    return None if holder is None else holder.get("limit")


class LookupTruncationMiddleware:
    """Pure ASGI, so it adds two headers without buffering the body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        holder: dict = {}
        token = _note.set(holder)

        async def send_with_note(message):
            if message["type"] == "http.response.start" and holder.get("limit") is not None:
                headers = list(message.get("headers") or [])
                headers.append((TRUNCATED_HEADER.lower().encode(), b"true"))
                headers.append((LIMIT_HEADER.lower().encode(),
                                str(holder["limit"]).encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_note)
        finally:
            _note.reset(token)
