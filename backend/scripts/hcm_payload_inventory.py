"""Walk every HCM endpoint and write down exactly what it sends — field by field.

Phase 0 of docs/HCM_TO_SCM_MASTERS_PLAN.md. Before SCM builds its own masters for
the data HCM serves today, every node of every payload has to be known: its path,
its type, how often it is filled, and a few example values. This produces that, as
one JSON + one Markdown report per run, so the masters are designed off the real
feed rather than off what the mappers happen to read.

Read-only against HCM: GET requests only. Writes nothing to the database and needs
no DATABASE_URL — only the HCM URL and key.

    python -m scripts.hcm_payload_inventory                       # URL + key from backend/.env
    python -m scripts.hcm_payload_inventory --base-url http://host:8009/api --api-key sk_...
    python -m scripts.hcm_payload_inventory --only employees positions
    python -m scripts.hcm_payload_inventory --out ../docs/hcm-samples

Personal data never reaches the output: every record goes through
`mappers.scrub_raw` (bank, salary, PAN, Aadhaar, DOB, gender, photo …) first, and
the example values of any contact field (email, phone, mobile) are masked. The key
itself is never written anywhere.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from app.platform.hcm.mappers import scrub_raw

# Every list endpoint HCM has ever served SCM, including the ones the sync skips —
# the point is to see ALL of it, not only what is mirrored today.
ENDPOINTS = [
    "offices", "departments", "sections", "roles", "position-levels", "projects",
    "positions", "employees", "facility-masters", "facilities",
    "position-assignments", "organization-levels",
]

# The list feed and the detail record differ (email/phone are only on the employee
# detail), so one detail record of each of these is fetched as well.
DETAIL_ENDPOINTS = ["employees", "positions", "offices"]

EXAMPLES_PER_FIELD = 3
SAMPLES_PER_ENDPOINT = 3
_CONTACT_WORDS = ("email", "phone", "mobile", "contact_no", "whatsapp")


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "empty-string" if not value.strip() else "string"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _mask(path: str, value: Any) -> Any:
    leaf = path.rsplit(".", 1)[-1].lower()
    if isinstance(value, str) and any(word in leaf for word in _CONTACT_WORDS):
        return (value[:2] + "***" + value[-2:]) if len(value) > 4 else "***"
    if isinstance(value, str) and len(value) > 80:
        return value[:77] + "..."
    return value


class FieldStats:
    """What one node path looks like across every record of an endpoint."""

    def __init__(self) -> None:
        self.present = 0          # records where the key exists at all
        self.filled = 0           # … and holds something other than null / "" / [] / {}
        self.types: dict[str, int] = defaultdict(int)
        self.examples: list[Any] = []
        self.distinct: set[str] = set()
        self.distinct_capped = False

    def add(self, path: str, value: Any) -> None:
        self.present += 1
        kind = _type_name(value)
        self.types[kind] += 1
        if kind in ("null", "empty-string") or value in ([], {}):
            return
        self.filled += 1
        if kind in ("list", "object"):
            return
        shown = _mask(path, value)
        key = json.dumps(shown, default=str)
        if len(self.distinct) < 1000:
            self.distinct.add(key)
        else:
            self.distinct_capped = True
        if len(self.examples) < EXAMPLES_PER_FIELD and shown not in self.examples:
            self.examples.append(shown)


def _walk(record: Any, prefix: str, stats: dict[str, FieldStats]) -> None:
    """Every key path in a record. A list of objects is entered as `path[]`."""
    if isinstance(record, dict):
        for key, value in record.items():
            path = f"{prefix}.{key}" if prefix else key
            stats.setdefault(path, FieldStats()).add(path, value)
            if isinstance(value, dict):
                _walk(value, path, stats)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        _walk(item, f"{path}[]", stats)


class Hcm:
    def __init__(self, base_url: str, api_key: str, timeout: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = httpx.Client(
            headers={"X-API-Key": api_key}, timeout=httpx.Timeout(timeout),
            transport=httpx.HTTPTransport(retries=2),
        )

    def get(self, url: str, params: dict | None = None) -> Any:
        last: Exception | None = None
        for attempt in range(4):
            try:
                resp = self.http.get(url, params=params)
                resp.raise_for_status()
                return resp.json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (401, 403, 404):
                    raise
                last = exc
            except httpx.HTTPError as exc:
                last = exc
            time.sleep(1.5 * (attempt + 1))
        raise last or RuntimeError(url)

    def fetch_all(self, endpoint: str) -> tuple[list[dict], int | None]:
        """Every row, following pagination. Only the QUERY of HCM's `next` is used —
        HCM builds the link from the host it sees behind its proxy and drops the port
        (the same reason `client.HcmClient` does this)."""
        url = f"{self.base_url}/{endpoint}/"
        params: dict = {"page_size": 500}
        rows: list[dict] = []
        declared: int | None = None
        while True:
            data = self.get(url, params)
            if isinstance(data, dict) and "results" in data:
                rows.extend(r for r in (data["results"] or []) if isinstance(r, dict))
                if isinstance(data.get("count"), int):
                    declared = data["count"]
                nxt = data.get("next")
            elif isinstance(data, list):
                rows.extend(r for r in data if isinstance(r, dict))
                nxt = None
            else:
                nxt = None
            if not nxt:
                return rows, declared
            params = {k: v[0] for k, v in parse_qs(urlparse(nxt).query).items()}
            params.setdefault("page_size", 500)


def _row_id(row: dict) -> Any:
    if row.get("id") is not None:
        return row["id"]
    nested = row.get("employee")
    return nested.get("id") if isinstance(nested, dict) else None


def inventory(hcm: Hcm, endpoint: str) -> dict:
    started = time.monotonic()
    try:
        rows, declared = hcm.fetch_all(endpoint)
    except Exception as exc:  # noqa: BLE001 — one endpoint failing must not end the run
        reason = " ".join(str(exc).split())[:300]
        return {"endpoint": endpoint, "error": f"{type(exc).__name__}: {reason}"}
    rows = [scrub_raw(r) for r in rows]
    ids = [_row_id(r) for r in rows]
    stats: dict[str, FieldStats] = {}
    for row in rows:
        _walk(row, "", stats)

    detail = None
    if endpoint in DETAIL_ENDPOINTS and rows and _row_id(rows[0]) is not None:
        try:
            detail = scrub_raw(hcm.get(f"{hcm.base_url}/{endpoint}/{_row_id(rows[0])}/"))
        except Exception as exc:  # noqa: BLE001
            detail = {"error": f"{type(exc).__name__}: {exc}"}

    detail_only: list[str] = []
    if isinstance(detail, dict) and "error" not in detail:
        detail_stats: dict[str, FieldStats] = {}
        _walk(detail, "", detail_stats)
        detail_only = sorted(set(detail_stats) - set(stats))

    def mask_record(record: Any, prefix: str = "") -> Any:
        if isinstance(record, dict):
            return {k: mask_record(v, f"{prefix}.{k}" if prefix else k)
                    for k, v in record.items()}
        if isinstance(record, list):
            return [mask_record(v, f"{prefix}[]") for v in record]
        return _mask(prefix, record)

    total = len(rows)
    return {
        "endpoint": endpoint,
        "rows_served": total,
        "rows_declared": declared,
        "distinct_ids": len({i for i in ids if i is not None}),
        "seconds": round(time.monotonic() - started, 1),
        "fields": [
            {
                "path": path,
                "present_pct": round(100 * s.present / total, 1) if total else 0,
                "filled_pct": round(100 * s.filled / total, 1) if total else 0,
                "types": dict(s.types),
                "distinct_values": (f"{len(s.distinct)}+" if s.distinct_capped
                                    else len(s.distinct)),
                "examples": s.examples,
            }
            for path, s in sorted(stats.items())
        ],
        "detail_only_fields": detail_only,
        "samples": [mask_record(r) for r in rows[:SAMPLES_PER_ENDPOINT]],
        "detail_sample": mask_record(detail) if detail is not None else None,
    }


def to_markdown(report: dict) -> str:
    out = [f"# HCM payload inventory — {report['generated_at']}", "",
           f"Source: `{report['base_url']}`. Personal data scrubbed; contact values "
           "masked.", ""]
    out.append("| Endpoint | Served | Declared | Distinct ids | Fields |")
    out.append("|---|---|---|---|---|")
    for ep in report["endpoints"]:
        if "error" in ep:
            out.append(f"| `{ep['endpoint']}` | — | — | — | ERROR: {ep['error']} |")
        else:
            out.append(f"| `{ep['endpoint']}` | {ep['rows_served']} | "
                       f"{ep['rows_declared']} | {ep['distinct_ids']} | "
                       f"{len(ep['fields'])} |")
    for ep in report["endpoints"]:
        out += ["", f"## `{ep['endpoint']}`", ""]
        if "error" in ep:
            out.append(f"Not read: {ep['error']}")
            continue
        out.append("| Node | Filled % | Types | Distinct | Examples |")
        out.append("|---|---|---|---|---|")
        for f in ep["fields"]:
            types = ", ".join(f"{k}:{v}" for k, v in f["types"].items())
            examples = "; ".join(json.dumps(e, default=str) for e in f["examples"])
            out.append(f"| `{f['path']}` | {f['filled_pct']} | {types} | "
                       f"{f['distinct_values']} | {examples.replace('|', '/')} |")
        if ep["detail_only_fields"]:
            out += ["", "Only on the detail record: "
                    + ", ".join(f"`{p}`" for p in ep["detail_only_fields"])]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent.parent          # backend/
    env = _read_env_file(here / ".env")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", default=env.get("HCM_BASE_URL"))
    parser.add_argument("--api-key", default=env.get("HCM_API_KEY"))
    parser.add_argument("--only", nargs="*", choices=ENDPOINTS)
    parser.add_argument("--out", default=str(here.parent / "docs" / "hcm-samples"))
    parser.add_argument("--timeout", type=float,
                        default=float(env.get("HCM_TIMEOUT_SECONDS") or 30))
    args = parser.parse_args(argv)
    if not args.base_url or not args.api_key:
        print("HCM_BASE_URL and HCM_API_KEY are needed (backend/.env or --base-url "
              "/ --api-key).", file=sys.stderr)
        return 2

    hcm = Hcm(args.base_url, args.api_key, max(args.timeout, 30.0))
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_url": hcm.base_url,
        "endpoints": [],
    }
    for endpoint in args.only or ENDPOINTS:
        print(f"… {endpoint}", flush=True)
        result = inventory(hcm, endpoint)
        report["endpoints"].append(result)
        print(f"  {result.get('rows_served', '-')} rows"
              + (f"  ERROR {result['error']}" if "error" in result else ""), flush=True)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "hcm_payload_inventory.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8")
    (out / "hcm_payload_inventory.md").write_text(to_markdown(report), encoding="utf-8")
    print(f"Written to {out}/hcm_payload_inventory.{{json,md}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
