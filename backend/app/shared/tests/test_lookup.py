"""A capped dropdown lookup says it was cut, and the item catalog revalidates (2026-12-10).

Pure: no database. The middleware is exercised through a two-route app so the test
proves the header leaves the server, not merely that `cap()` returned fewer rows.
"""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.shared import lookup
from app.shared.lookup import LookupTruncationMiddleware, cap
from app.shared.masters.catalog import catalog_body, etag_matches


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(LookupTruncationMiddleware)

    @app.get("/cut")
    async def cut():
        # Asked for limit + 1 and got it: there is more than the ceiling.
        return cap(range(11), 10)

    @app.get("/whole")
    async def whole():
        return cap(range(10), 10)

    @app.get("/sync-cut")
    def sync_cut():
        # A sync endpoint runs in a worker thread with a COPY of the context — the
        # note must still reach the middleware, because the dict is shared.
        return cap(range(6), 5)

    return app


def test_cap_keeps_the_ceiling_and_drops_the_probe_row():
    assert cap([1, 2, 3], 2) == [1, 2]
    assert cap([1, 2], 2) == [1, 2]
    assert cap([], 2) == []


def test_cap_outside_a_request_still_cuts_and_records_nothing():
    assert cap(range(5), 3) == [0, 1, 2]
    assert lookup.was_truncated() is None


def test_a_cut_lookup_says_so_in_the_headers():
    client = TestClient(_app())
    response = client.get("/cut")
    assert response.json() == list(range(10))
    assert response.headers["x-result-truncated"] == "true"
    assert response.headers["x-result-limit"] == "10"


def test_a_whole_lookup_carries_no_truncation_header():
    response = TestClient(_app()).get("/whole")
    assert len(response.json()) == 10
    assert "x-result-truncated" not in response.headers


def test_a_sync_endpoint_reports_its_cut_too():
    response = TestClient(_app()).get("/sync-cut")
    assert response.headers["x-result-limit"] == "5"


def test_one_request_never_leaks_its_note_into_the_next():
    client = TestClient(_app())
    assert client.get("/cut").headers.get("x-result-truncated") == "true"
    assert "x-result-truncated" not in client.get("/whole").headers


def test_catalog_etag_is_stable_and_changes_with_the_content():
    rows = [{"id": 1, "code": "A-0001", "name": "Cable"}]
    body, etag = catalog_body(rows)
    assert catalog_body(rows)[1] == etag
    assert catalog_body(rows + [{"id": 2, "code": "A-0002", "name": "Plug"}])[1] != etag
    assert b'"total":1' in body


def test_etag_matching_reads_lists_and_weak_tags():
    etag = '"abc"'
    assert etag_matches('"abc"', etag)
    assert etag_matches('"x", W/"abc"', etag)
    assert etag_matches("*", etag)
    assert not etag_matches(None, etag)
    assert not etag_matches('"other"', etag)
