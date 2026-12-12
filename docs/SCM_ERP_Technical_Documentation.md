# SCM ERP — Technical Documentation

**Document:** Tech stack and complete codebase guide
**Prepared on:** 12 November 2026
**Version:** 1.0
**Applies to:** the `SCM-UPDATED` repository (backend, frontend, deployment and scripts)

---

## How to read this document

This document is written for anyone joining the project — a developer, a tester, a
support engineer or a manager who wants to know what is inside the box. It has three
parts:

1. **Part A — The tech stack.** Every major tool and library we use, and *why* we chose it.
2. **Part B — The big picture.** How the system is laid out and how a request travels.
3. **Part C — The codebase, folder by folder and file by file.** What every folder,
   sub-folder and file is for, in plain words.

Where a folder holds many files of the same kind (for example 211 database migration
files, or test files), we explain the group once and list the names, rather than
repeat the same sentence 200 times.

### What the system does, in one paragraph

SCM ERP is a supply-chain system for a large field operation (mobile medical units,
branch offices, warehouses). A person in the field raises an **Indent** (a request for
material). It is **approved** by their managers. The store tries to **allocate** it
from stock; whatever is short becomes a **Material Request**, which procurement turns
into a **Requisition → RFQ → Quotation → Purchase Order**. The supplier delivers, the
warehouse does **Gate entry → GRN → Quality check → Putaway**, and the goods become
**Stock**. Stock is then **Issued**, packed into **Consignments**, **Dispatched** through
logistics (own vehicle, courier or third-party carrier), and finally **Acknowledged**
by the person who asked for it. Returns, reports, approvals, notifications and
integrations with other company systems sit around this main flow.

```
Indent → Approval → Allocation → (Material Request → Requisition → RFQ → Quotation → PO)
       → Gate entry → GRN → QC → Putaway → Stock → Issue → Consignment → Dispatch
       → Delivery → Acknowledgement        (+ Returns, Reports, Integrations)
```

---

# PART A — THE TECH STACK, AND WHY

## A.1 Summary table

| Layer | Technology | Version (minimum) | Why in one line |
|---|---|---|---|
| Backend language | Python | 3.11 (3.12 in Docker) | Readable, huge ecosystem, fast to build business logic |
| Web framework | FastAPI | 0.115 | Async, fast, automatic validation and API docs |
| App server (dev) | Uvicorn | 0.34 | Lightweight async server with auto-reload |
| App server (prod) | Gunicorn + Uvicorn workers | 23.0 | Uses every CPU core, restarts crashed workers |
| ORM | SQLAlchemy 2.0 (async) | 2.0.36 | Mature, typed, works with async MySQL |
| Migrations | Alembic | 1.14 | The standard migration tool for SQLAlchemy |
| Database | MySQL | 8.0+ (8.4 in Docker) | Company standard, reliable, well understood by the DB team |
| DB driver | aiomysql / PyMySQL | 0.2 / 1.1 | Async driver for the app, sync driver for scripts |
| Validation | Pydantic v2 + pydantic-settings | 2.10 | Request/response checking and `.env` config loading |
| Auth tokens | python-jose, PyJWT | 3.3 / 2.10 | JWT login tokens; PyJWT for Ed25519 SSO passes |
| Passwords | passlib + bcrypt | 1.7 / 4.2 | Industry-standard slow password hashing |
| HTTP client | httpx + tenacity | 0.28 / 9.0 | Async calls to HCM and other systems, with retries |
| Scheduler | APScheduler | 3.10 | Periodic jobs: HCM sync, reminders, escalation |
| Cache | Redis (optional) | 7.4 | Shared cache, rate limiter, login throttle across workers |
| Metrics | prometheus-fastapi-instrumentator | 7.0 | Per-endpoint latency and pool gauges on `/metrics` |
| Excel | openpyxl | 3.1 | Masters template/export/import, report exports |
| PDF | reportlab | 4.2 | RFQ and PO PDFs attached to vendor emails |
| Backend tests | pytest + pytest-asyncio | 8.3 / 0.25 | Standard Python test runner with async support |
| Frontend language | TypeScript | 5.7 | Catches mistakes before they reach the user |
| UI library | React | 18.3 | Component model, huge community, team knows it |
| Build tool | Vite | 6.0 | Very fast dev server and production build |
| Styling | Tailwind CSS v4 | 4.0 | Utility classes, consistent spacing/colours, no CSS sprawl |
| Component kit | HeroUI | 2.8 | Accessible, themeable ready-made components |
| Server state | TanStack Query | 5.62 | Caching, refetching and loading states for API data |
| HTTP | axios | 1.7 | One client with interceptors for token and errors |
| Routing | React Router | 6.28 | Page navigation and nested routes |
| Forms | react-hook-form + zod | 7.54 / 3.24 | Fast forms with schema validation |
| Small state | zustand | 4.5 | Tiny global stores where React Query does not fit |
| Charts | recharts | 2.12 | Dashboard charts |
| Icons | lucide-react | 0.468 | Clean, consistent icon set |
| Animation | framer-motion | 12 | Smooth transitions, drag-to-reorder (route builder) |
| Printing / labels | react-to-print, react-barcode, qrcode.react | — | Printing documents, barcodes and QR labels |
| Spreadsheets in browser | xlsx (SheetJS) | 0.18 | Excel templates and uploads on screen |
| Dates | dayjs | 1.11 | Small date library, IST formatting |
| Long lists | react-window | 1.8 | Draws only visible rows of very long lists |
| Frontend tests | Vitest + Testing Library + jsdom | 2.1 / 16 | Fast tests that match the Vite setup |
| Containers | Docker + Docker Compose | — | Same environment everywhere; one command to run all |
| Web server (prod) | nginx 1.27 | — | Serves the built frontend, compresses, proxies `/api` |

## A.2 Backend choices explained

**Python + FastAPI.** The system is mostly business rules — "can this indent be
approved?", "how much stock is free?", "who signs next?". Python lets us write those
rules clearly. FastAPI is built on async I/O, so one process can wait on many database
and HCM calls at the same time instead of blocking. It validates every request with
Pydantic, so bad input is rejected before it reaches our logic, and it produces
interactive API docs (`/docs`) for free.

**Async everywhere.** Most time in an ERP request is spent waiting — on MySQL, on HCM,
on mail. Async lets the server serve other users during that wait. That is why the
project rule says "async everywhere", and why heavy CPU work (bcrypt password checks,
SMTP/IMAP) is pushed off the main loop into threads.

**SQLAlchemy 2.0 (async) + Alembic.** SQLAlchemy maps tables to Python classes and
builds safe SQL (no string-built queries, so no SQL injection). Version 2.0 has proper
async support and typing. Alembic records every schema change as a migration file, so
any database can be brought to the same shape. A `bootstrap` script wraps Alembic and
also creates tables that history never had a migration for.

**MySQL (not Postgres).** The company's database team runs MySQL and owns several of
the tables (stock, warehouse). The design therefore avoids Postgres-only features
(JSONB, partial indexes, `ON CONFLICT`) and uses portable JSON columns, row-lock
numbering and app-level checks. There is deliberately **no SQLite fallback** — the
tests run on real MySQL so they behave exactly like production.

**Pydantic + pydantic-settings.** Every request and response shape is a Pydantic model
(the `schemas.py` in each module). Settings come only from `backend/.env` through
pydantic-settings; secrets have **no defaults in code**, so a missing secret stops the
app at startup instead of silently using a weak value.

**JWT + bcrypt.** There is no separate users table — identity comes from the HCM
employee mirror. The app checks a local password (bcrypt hash) and issues its own JWT.
PyJWT is added because the company SSO (Bavya, from bhsdb.in) signs passes with
Ed25519, which python-jose cannot verify.

**httpx + tenacity.** HCM (the HR system) and the organisation directory are external
HTTP services. httpx gives async calls; tenacity adds retries with back-off; our own
client adds a circuit breaker so a dead HCM does not hang the app.

**APScheduler.** Runs the periodic jobs — HCM sync, approval reminders and escalation,
monthly indent alerts. It runs in **one** dedicated `worker` container only, never in
web workers, so jobs never run twice.

**Redis (optional).** With several Gunicorn workers, per-process memory is not shared.
Redis holds the permission cache, rate limiter and login throttle for all workers. If
`REDIS_URL` is not set (local development), everything falls back to an in-memory dict.

**Gunicorn.** One Uvicorn process uses one CPU core. In containers, Gunicorn runs
several Uvicorn workers so the server uses the whole machine and replaces any worker
that dies.

**openpyxl / reportlab.** Masters are loaded from Excel, and reports are exported to
Excel/CSV — openpyxl does that. Vendors receive RFQs and POs as PDFs — reportlab draws
them.

**Prometheus instrumentator.** Exposes latency per endpoint and database pool usage on
`/metrics` so performance problems can be measured, not guessed.

## A.3 Frontend choices explained

**React 18 + TypeScript.** Screens are built from small reusable components. TypeScript
types mirror the backend schemas, so a renamed field breaks the build instead of
breaking a screen in front of a storekeeper.

**Vite.** Starts the dev server in under a second and rebuilds instantly on save. It
also proxies `/api` to the backend during development, so no CORS setup is needed
locally.

**Tailwind v4 + HeroUI.** HeroUI supplies accessible building blocks (buttons, inputs,
dialogs, tables); Tailwind handles layout and spacing. The theme lives in one place
(`hero.ts` + `src/index.css`), so the whole app keeps one look and supports dark mode.

**TanStack Query + axios.** Almost all frontend state is "data from the server".
React Query caches it, refetches it when stale, and gives loading/error states. All
HTTP goes through one axios client (`src/shared/api/client.ts`) which attaches the
token and turns every server error into one readable message.

**react-hook-form + zod.** Large document forms (indent, PO, GRN, issue) stay fast and
validated as the user types.

**Vitest + Testing Library.** Tests run in the same toolchain as the build and test
components the way a user sees them. Each module keeps its tests in its own `tests/`
folder.

## A.4 Infrastructure choices explained

**Docker Compose** (`compose.yaml`) runs the whole stack: `db` (MySQL 8.4), `redis`,
`migrate` (runs once to upgrade the schema, then exits), `backend` (Gunicorn API),
`worker` (the single scheduler process), `backup` (scheduled `mysqldump`) and
`frontend` (nginx serving the built React app and proxying `/api`).

**nginx** serves static files compressed (the bundle drops from ~4.4 MB to ~1.1 MB),
rate-limits the login endpoints, and forwards API calls to the backend.

**Backups** are a scheduled logical dump (`deploy/backup.sh`) to a host directory that
should be on separate storage.

---

# PART B — THE BIG PICTURE

## B.1 Top-level layout

```
SCM-UPDATED/
├── backend/        FastAPI application, migrations, scripts, tests
├── frontend/       React + Vite application
├── deploy/         Server deployment, backup and MySQL tuning files
├── scripts/        Windows PowerShell helpers to start/stop dev servers
├── docs/           Project documentation (this file)
├── compose.yaml    Docker Compose definition of the full stack
├── .env.deploy.example  Template of every environment variable for deployment
├── CLAUDE.md       Architecture rules and design decisions log
├── README.md       Setup guide (install, run, test)
└── bug_sheet.md    QA bug findings, root causes and fix status
```

## B.2 The layer rule (backend)

The backend is split into four layers. Code may only import "downwards":

```
modules  →  platform  →  shared  →  core
```

* **core** — the plumbing: config, database connection, security, errors, paging.
* **shared** — things every module needs: all enums (statuses), master data tables,
  document numbering, packing arithmetic, limits.
* **platform** — company-wide services: HCM mirror, login, roles and permissions,
  approval engine, rules engine, settings, mail, notifications, numbering.
* **modules** — the business areas: inventory, indents, procurement, logistics,
  warehouse, returns, plus accounts, approvals, home, alerts, reports, integrations.

The business modules are also chained, and each may only use the ones **before** it:

```
inventory → indents → procurement → logistics → warehouse → returns
```

When an earlier module needs to tell a later one something (for example "this
material request is approved, raise a requisition"), it uses a **hook** — a list of
functions the later module registers at start-up — instead of importing it.

## B.3 The five-file module pattern

Every backend module has the same shape:

| File | What it holds |
|---|---|
| `models.py` | The database tables this module owns (SQLAlchemy classes) |
| `schemas.py` | The request and response shapes (Pydantic) |
| `service.py` | **All** business logic |
| `router.py` | The HTTP endpoints — 3 to 5 lines each, just call the service |
| `tests/` | Tests for this module |

Table names start with the owning module's prefix: `hcm_` (HR mirror), `mst_`
(masters), `ind_` (indents), `pro_` (procurement), `lgs_` (logistics), `stk_`/`inv_`
(inventory), `whs_`/`inb_`/`out_` (warehouse), `rbac_` (roles), `wf_` (workflow),
`sys_` (settings), `acc_` (accounts), `mi_` (monthly indent), `rule_` (rules engine).

## B.4 How a request travels

1. The user clicks a button in the React app.
2. The page calls a function in its module's `api.ts`, which uses the shared axios
   client. The client adds the JWT token.
3. nginx (production) or Vite (development) forwards `/api/...` to FastAPI.
4. FastAPI matches the route in a module's `router.py`. The route's
   `Depends(require_permission("..."))` checks the user has the permission.
5. The router calls one function in `service.py`, which loads the document, checks its
   current status, makes the change, writes an audit row and commits.
6. If an approval is needed, the service calls the **workflow engine**. If stock moves,
   it calls **`inventory.service.move_stock()`**, the only function allowed to change
   physical stock (it always writes a ledger row).
7. The response goes back as JSON. Errors always come back in one shape:
   `{ "success": false, "error": ... }`, and the frontend shows them as a readable
   sentence.

## B.5 Key rules that keep the system safe

* Every endpoint checks a permission on the server — hiding a button is not security.
* Statuses are always enums from `shared/enums.py`, never typed strings.
* Physical stock changes only through `move_stock()`; reservations only through
  `inventory/allocation.py`; the stock ledger is never edited or deleted.
* Approvals only through `platform/workflow/engine.py`; approval history is never deleted.
* HCM mirror tables are read-only — only the sync writes them.
* Lists are always paginated `{items, total, page, size}`.
* No secrets or hosts in code — everything from `.env`.

---

# PART C — THE CODEBASE, FOLDER BY FOLDER

## C.1 Root folder

| File / folder | Use |
|---|---|
| `README.md` | Step-by-step setup: prerequisites (Python 3.11, Node 18+, MySQL 8), installing, running the backend and frontend, running tests. |
| `CLAUDE.md` | The project's rule book and design log: architecture, non-negotiable rules, and a dated record of every important business decision (why a screen behaves as it does). Read before structural changes. |
| `bug_sheet.md` | QA findings (bug IDs like SCM_0051…), the root cause found in code, the fix plan and implementation status. |
| `compose.yaml` | Docker Compose file that defines the production-style stack: `db`, `redis`, `migrate`, `backend`, `worker`, `backup`, `frontend`. Lists every environment variable the containers receive. |
| `.env.deploy.example` | Template for the deployment environment file — every key, with comments, no real secrets. |
| `.gitignore` | Files Git should never track (virtual env, `node_modules`, `.env`, logs, uploads). |
| `backend/` | The API server (Part C.2). |
| `frontend/` | The web application (Part C.3). |
| `deploy/` | Deployment helpers (Part C.4). |
| `scripts/` | Developer start/stop scripts for Windows (Part C.5). |
| `docs/` | Documentation (this file). |

---

## C.2 `backend/` — the API server

### C.2.1 Files directly in `backend/`

| File | Use |
|---|---|
| `requirements.txt` | Every Python package the backend needs, with minimum versions and comments on why some are pinned (e.g. bcrypt < 5). |
| `Dockerfile` | Builds the backend container image (Python 3.12 slim, non-root user, installs requirements, runs Gunicorn). |
| `gunicorn.conf.py` | How the API runs inside a container: number of workers, worker class (Uvicorn), timeouts. Explains why one process is not enough. |
| `alembic.ini` | Alembic configuration (where migrations live, logging). |
| `pytest.ini` | Pytest settings (async mode, test paths). |
| `conftest.py` | Shared test fixtures: creates the `scm_erp_test` MySQL database from `.env` credentials and gives each test a fresh schema. |
| `check_db.py` | Small developer helper: connects and runs a quick SQL check against the configured database. |
| `check_serials.py` | Developer helper: loads one GRN and prints its serial-number details for debugging. |
| `fetch_logs.py` | Developer helper: prints recent application log rows from the database. |
| `fetch_receipt.py` | Developer helper: fetches one receipt (GRN) through the service and prints it as JSON. |
| `.env` / `.env.example` | (`.env` is not committed) Environment settings: database URL, secret key, HCM URL and key, mail, Redis, etc. `.env.example` shows the keys. |

### C.2.2 `backend/alembic/` — database migrations

| File / folder | Use |
|---|---|
| `env.py` | Tells Alembic how to connect (async engine from `DATABASE_URL`) and which models to compare against (`app/all_models.py`). |
| `script.py.mako` | Template used when a new migration file is generated. |
| `versions/` | **211 migration files.** Each one is a single, dated change to the database: add a table, add a column, add an index, rename status values, or *merge* two branches of history back into one ("merge" revisions have no schema of their own). File names start with a revision id (e.g. `0d4e5f6a7b8c_hcm_roles_mirror.py`, `11306f9217e6_stock_per_combination.py`). They run in order with `alembic upgrade head`; in practice you run `python -m scripts.bootstrap`, which does that and fills any gaps. |

### C.2.3 `backend/app/` — the application

| File | Use |
|---|---|
| `main.py` | The FastAPI entry point. Creates the app, sets CORS, installs the one error handler, adds `/health` and `/metrics`, includes every module's router, syncs permissions and menu pages at start-up, and starts the schedulers (only when `RUN_SCHEDULERS` is true). |
| `all_models.py` | Imports every model file so the database metadata knows all tables. Used by Alembic, bootstrap and tests. |
| `__init__.py` | Marks the folder as a Python package (files with this name exist in every package folder and are usually empty). |

### C.2.4 `backend/app/core/` — the plumbing

| File | Use |
|---|---|
| `config.py` | Reads settings from `.env` only. Required values (database URL, secret key, HCM URL/key) have no defaults, so the app refuses to start without them. |
| `database.py` | Creates the async database engine, the session factory and the `Base` class all models inherit from. Pool size comes from the environment. |
| `security.py` | Password hashing (bcrypt, run in a thread so it does not block) and JWT token create/verify. |
| `dependencies.py` | `get_current_user` (reads the token, loads the HCM employee) and `require_permission("code")` used on every endpoint. |
| `exceptions.py` | One error shape for the whole system. Custom `AppException` classes and handlers that turn every failure (ours, FastAPI's, the database's) into `{success:false, error}`. |
| `pagination.py` | Standard `page`/`size` parameters and the `{items, total, page, size}` list wrapper. |
| `cache.py` | Shared cache and counters (Redis, or an in-memory fallback). Used for the permission cache, rate limiter and login throttle. |
| `throttle.py` | Per-IP-address throttling of the public doors (login, forgot password, SSO) so they cannot be hammered. |

### C.2.5 `backend/app/shared/` — used by every module

| File | Use |
|---|---|
| `enums.py` | **Every status and type value in the system** (indent status, PO status, doc types, tracking types…). Nobody types a raw status string anywhere else. |
| `numbering.py` | Document numbers (e.g. `BHS/104/2026-27/PO0013`) from the `sys_doc_series` table, using a row lock so two users never get the same number; falls back safely if a series is missing. |
| `packing.py` | Pure arithmetic for pack hierarchies (tablet → strip → box → carton): breakdowns, totals, part packs, checks. Mirrored on the frontend. |
| `ceiling.py` | The rule "a quantity asked for may come down, never go up" for material requests, requisitions and quotation changes. |
| `limits.py` | Maximum sizes for one request (500 lines, 5,000 serials, etc.) to stop a single request locking the database. |
| `scope.py` | Answers "whose rows may this login read?" — data visibility by region/office, separate from which screens a person sees. |
| `evaluation.py` | Ranking competing quotes (vendor quotations and carrier quotes use the same scoring). |
| `money.py` | One rounding rule for final payable amounts. |
| `time.py` | The one clock (IST) every module reads, so dates do not disagree between Python and MySQL. |
| `uom.py` | Whether a unit can be divided (decimals allowed or not) and how to split a quantity fairly across requests. |
| `org_scope_schemas.py` | Shared request/response fields for organisation, department, project and year on documents. |

#### `backend/app/shared/models/` — shared tables

| File | Use |
|---|---|
| `base.py` | Small helpers every model uses (timestamps, common column types). |
| `master.py` | All `mst_` master tables: items, categories, brands, manufacturers, UOM, HSN/tax, vendors, packaging, payment terms, BOMs, organisations, etc. |
| `warehouse.py` | The `whs_` warehouse and storage-location master tables (warehouses, locations tree, storage types). Kept in shared because the masters API needs them too. |
| `combination.py` | The brand / variant / model columns every transaction line carries. |

#### `backend/app/shared/masters/` — the masters API

| File | Use |
|---|---|
| `defs.py` | One `MasterDef` entry per master table — this list *is* the whole masters API (fields, validation, permissions, usage checks). |
| `crud.py` | One generic list/create/update/deactivate implementation driven by the `MasterDef` entries. |
| `router.py` | Master-data endpoints generated from the registry, plus the read-only HCM mirror lists. |
| `bulk.py` | Excel template, export and all-or-nothing import for every master. |
| `messages.py` | Friendly error messages for storekeepers instead of developer messages. |
| `combinations.py` | Item combinations (item + brand + variant + model). |
| `packs.py` | Reads pack hierarchies from the database for documents (the DB half of `shared/packing.py`). |
| `short_codes.py` | The three-letter code rule for 14 masters (categories, brands, …). |
| `warehouse_addresses.py` | A warehouse's multiple shipping addresses, with one default. |
| `tests/test_masters.py` | Tests for the masters API. |

#### `backend/app/shared/tests/`
`test_ceiling.py`, `test_container_size_blank.py`, `test_limits.py`, `test_scope.py`,
`test_warehouse_addresses.py` — tests for the shared rules above.

---

### C.2.6 `backend/app/platform/` — company-wide services

#### `platform/auth/` — signing in
| File | Use |
|---|---|
| `router.py` | `/api/auth/login`, `/api/auth/me` (who am I, my permissions, my menu), position switching, profile. |
| `service.py` | Checks the password, builds the session for the selected HCM position, issues the JWT. |
| `schemas.py` | Login request and `/me` response shapes. |
| `bavya_sso.py` | Single sign-on for the Director from bhsdb.in: verifies the Ed25519-signed one-time pass. |

#### `platform/hcm/` — mirror of the HR system
| File | Use |
|---|---|
| `client.py` | Async HTTP client for HCM: API key, 5 s timeout, 3 retries, circuit breaker. |
| `mappers.py` | Converts HCM JSON into our columns. **Every HCM field name lives only here.** |
| `models.py` | The read-only `hcm_` tables (employees, positions, offices, departments, roles, sections…). |
| `sync.py` | The only code that writes `hcm_` tables. Pulls parents first, then children; runs post-sync hooks (e.g. rebuild stocking points). |
| `service.py` | Read helpers over the mirror (who holds a position, who reports to whom). |
| `scheduler.py` | Runs the periodic HCM sync on the admin-configured interval. |
| `router.py` | Admin endpoints: sync now, set the schedule. |
| `tests/` | `test_hcm_resilience.py`, `test_hcm_schedule.py`, `test_hcm_sync.py`, `test_mappers.py`. |

#### `platform/rbac/` — roles and permissions
| File | Use |
|---|---|
| `permissions.py` | The master list of permission codes (`indent.create`, `po.approve`, …). No code may be invented elsewhere. |
| `models.py` | `rbac_` tables: roles, permissions, grants, menu pages. |
| `service.py` | Works out a user's effective roles, permissions and menu for their active position (with caching). |
| `profiles.py` | Job Profiles — finer-grained grant units than HCM roles. |
| `page_registry.py` | Keeps the menu table in step with the screens that exist; retires old pages without losing grants. |
| `router.py` / `schemas.py` | Read endpoints and shapes for roles/permissions. |
| `tests/test_auth_rbac.py` | Login and permission tests. |

#### `platform/workflow/` — the approval engine
| File | Use |
|---|---|
| `engine.py` | The five functions modules use: `start`, `act`, `current_approvers`, `pending_for_user`, `history`. |
| `resolver.py` | Given a stage and a document, works out which real people may approve. |
| `ladder.py` | Project-wise approval ladders by HCM rank; climbs the raiser's reporting line at submit time and freezes the chain. |
| `ladder_config.py` | Service for the Approvals Config screen: read, preview, save, copy ladders. |
| `custom_ladder.py` | Hand-built ladders: an ordered list of specific posts, no climbing. |
| `posts.py` | Local approval posts — "chairs" that exist in SCM but not in HCM. |
| `flow_config.py` | One screen's worth of configuration: every document type and its chain. |
| `conditions.py` | Evaluates conditions ("amount > 50,000") for the approval and rules engines. |
| `fallback.py` | Safety net: when configuration is missing, documents are never stranded — a fallback is used and logged. |
| `doc_registry.py` | Where each document type stores its "waiting on whom" snapshot. |
| `reminders.py` | Reminds approvers about overdue approvals. |
| `escalation.py` | After 24 h at a rung, moves the approval up the document's own ladder; flags items stuck at the last rung. |
| `scheduler.py` | Timer for reminders and escalation. |
| `models.py` | `wf_` tables: workflows, stages, instances, actions (history). |
| `router.py` / `service.py` / `schemas.py` | My Approvals inbox and document audit trail endpoints. |
| `tests/` | `test_conditions.py`, `test_doc_registry.py`, `test_doc_type_wiring.py`, `test_escalation_rules.py`, `test_escalation_sweep.py`, `test_fallback.py`, `test_ladder.py`, `test_local_post_raiser.py`, `test_workflow.py`. |

#### `platform/rules/` — the rules engine
| File | Use |
|---|---|
| `models.py` | `rule_` tables: a rule = event + conditions + actions, as data. |
| `evaluator.py` | `fire(event, context)` — runs matching rules and returns the actions. |
| `conflicts.py` | Detects two rules that would answer the same question differently, at save time. |
| `service.py` / `router.py` / `schemas.py` | Rule CRUD and the catalogue of events/actions. |
| `tests/` | `test_conflicts.py`, `test_rules.py`. |

#### `platform/settings/` — system settings and shared stores
| File | Use |
|---|---|
| `models.py` | `sys_` tables: settings, document series, sync log, sessions, credentials, audit log, attachments. |
| `service.py` | Key/value settings helpers, HCM schedule, and `write_audit`. |
| `attachments.py` | Upload/download/delete of files for any document, with extension and file-signature checks and a 20 MB cap. |
| `clientinfo.py` | Records IP, device, browser and OS of each request for the audit log. |
| `codeformat.py` | The configurable formula for asset/consumable codes. |
| `router.py` / `schemas.py` | Settings endpoints and grouped shapes for the Settings screen. |
| `tests/` | `test_attachments.py`, `test_settings.py`. |

#### `platform/admin/` — administration
| File | Use |
|---|---|
| `users.py` | Grant an HCM employee access to SCM (create login, reset password, deactivate). |
| `groups.py` | User groups ("everyone with role X"), membership worked out on read. |
| `numbering.py` | Edit document number series safely. |
| `notifications.py` | Who is told when an event or approval stage is reached. |
| `app_logs.py` | Privacy-safe operational logs for Settings > App Logs. |
| `router.py` / `schemas.py` | Admin endpoints and request shapes. |
| `tests/` | `test_admin.py`, `test_app_logs.py`, `test_numbering.py`. |

#### `platform/doc_numbering/` — the number card on forms
| File | Use |
|---|---|
| `service.py` | What a form's number card shows: fields, options and a preview of the next number. |
| `scope.py` | The rule that organisation/department/project/year are copied from the previous document or selected, never "NA". |
| `router.py` | `/api/document-numbering/{doc_type}/card` and `/preview`. |
| `tests/` | `test_carry_or_select.py`, `test_doc_numbering.py`. |

#### Other platform services
| Folder / file | Use |
|---|---|
| `org_directory/service.py`, `router.py` | Read-only copy of the organisation directory feed (organisations and departments) used in document numbers. Test: `test_org_directory.py`. |
| `mail/client.py` | SMTP send / IMAP read, run in threads. |
| `mail/service.py` | Mail rules: logging, password-reset flow, who gets what. |
| `mail/template.py` | The company-branded HTML wrapper every email uses. |
| `mail/router.py`, `schemas.py` | Settings > Mail screen and forgot/reset password endpoints. |
| `mail/assets/` | `bavya-logo.png`, `scm-mark.png` — images embedded in emails. |
| `mail/tests/` | `test_password_reset.py`, `test_send_failure_resilience.py`. |
| `notifications/service.py`, `router.py` | Writes and reads each person's own notifications (the bell). Test: `test_links.py`. |
| `monthly_indent/` | Monthly indent cycles: `models.py` (`mi_` tables), `service.py` (cycle dates and alerts), `scheduler.py` (alert timer), `router.py`, `schemas.py`, test `test_monthly_indent.py`. |
| `home/` | Older role-aware home summary: `router.py`, `service.py`, `schemas.py`. |

---

### C.2.7 `backend/app/modules/` — the business modules

#### `modules/inventory/` — stock (the base module)
| File | Use |
|---|---|
| `models.py` | `stk_balance` (current stock per item/batch/location), `stk_ledger` (append-only movement history), reservations, material requests, stock transfers (STO), adjustments. |
| `service.py` | Inventory logic, including **`move_stock()`** — the only way physical stock changes. Also stock audits, transfers, material requests, valuation, replenishment. |
| `allocation.py` | The only code that moves quantity between "available" and "reserved". |
| `allocations.py` | Allocation documents: how much stock an approved indent actually gets, with its own approval. |
| `availability.py` | Read-only stock lookup in FEFO order (first expiry, first out). |
| `locations.py` | Stocking points (LIP, MDP, main warehouse), their tiers and parents, built from HCM sections. |
| `hooks.py` | Hand-off points to later modules (e.g. approved material request → procurement). |
| `enums.py`, `schemas.py`, `router.py` | Local enums, request/response shapes, endpoints. |
| `tests/` | `test_allocation.py`, `test_fefo.py`, `test_floor_scope_per_post.py`, `test_inventory.py`, `test_material_requests.py`, `test_mr_number_card.py`, `test_mr_quantity_ceiling.py`, `test_mr_with.py`, `test_new_features.py`, `test_sto_siblings.py`, `test_sto_stock_check.py`. |

#### `modules/indents/` — material requests from the field (the reference module)
| File | Use |
|---|---|
| `models.py` | `ind_` tables: indents, indent lines, STR source changes, receipts. |
| `service.py` | Create, edit, submit, approve, return, reject, acknowledge receipt; the "what is still owed" reading; Stock Transfer Requests (STR). The pattern every module copies. |
| `eligibility.py` | Which items a person may raise an indent for (item tags by role/region). |
| `hooks.py` | Where rejected goods from an acknowledgement are handed on (to returns). |
| `enums.py`, `schemas.py`, `router.py` | Local enums, shapes, endpoints. |
| `tests/` | 14 files covering indents, STR source rules, org scope, receipt photos, rejections, region scope, security, and the journey graph. |

#### `modules/approvals/` — the approver's workspace
| File | Use |
|---|---|
| `service.py` | Approver inbox, decisions, consolidation of many indents per item, reports. |
| `fulfilment.py` | Serving an indent from the approver's own stock at the moment of approval (STR source panel). |
| `models.py` | No tables (uses `wf_` and `ind_`). |
| `router.py`, `schemas.py` | Endpoints and shapes. |
| `tests/` | `test_approval_units.py`, `test_consolidation.py`. |

#### `modules/procurement/` — buying
| File | Use |
|---|---|
| `models.py` | `pro_` tables: requisitions, consolidations, RFQs, quotations, quote change requests, purchase orders, PO revisions, payment milestones. |
| `service.py` | The buying chain: requisition → RFQ → quotation → comparison → PO; amendments, approvals, despatch notes. |
| `consolidation.py` | Purchase sheets: many requisitions combined into one tender. |
| `demand_pool.py` | Read-only view of every outstanding quantity and which buying stage it is in. |
| `ledger.py` | The buying trail — every procurement document in one register. |
| `stats.py` | KPIs for procurement screens and overview. |
| `suppliers.py` | Supplier register and their portal logins; bank details and GST rules. |
| `packing.py` | How PO goods are to be packed and the supplier's pack-change answers. |
| `po_documents.py` | Supplier invoices and delivery challans filed against a PO. |
| `quote_otp.py` | Emailed one-time code a vendor must enter before a quotation counts. |
| `vendor_documents.py` | Branded PDF copies of RFQs/POs for vendor emails. |
| `router.py`, `schemas.py` | Endpoints (staff and supplier portal) and shapes. |
| `tests/` | `test_ledger_with.py`, `test_mail_session_recovery.py`, `test_org_scope.py`, `test_po_despatch_status.py`, `test_procurement.py`, `test_quantity_ceiling.py`, `test_quotation_lifecycle.py`, `test_rfq_due_date.py`, `test_supplier_bank_and_state.py`. |

#### `modules/logistics/` — the outward transport leg
| File | Use |
|---|---|
| `models.py` | `lgs_` tables: transport requests (shipments), carrier quotes, shipment events, crew, road distances; plus the original GRN/issue tables. |
| `transport.py` | Shipments from "we need a truck" to "it arrived": modes, tender, award, carrier confirmation, delivery, acknowledgement, activity ledger. |
| `service.py` | Older GRN / QC / issue logic of the original build. |
| `partners.py` | Logistics vendor (carrier) register and their portal logins. |
| `own_vehicle.py` | Company vehicle loads: vehicle type, crew, odometer readings with photos. |
| `carrier_invoices.py` | Freight invoices filed by the carrier. |
| `routing.py` | Road distances (OSRM if configured, else calibrated estimates) for the load planner. |
| `hooks.py` | Hand-back points to the documents being carried (release, delivery). |
| `enums.py`, `schemas.py`, `router.py` | Modes and statuses, shapes, endpoints (including `/api/carrier/*` for the portal). |
| `tests/` | `test_evaluation.py`, `test_logistics.py`, `test_own_vehicle.py`, `test_partners.py`, `test_recommendation.py`, `test_routing.py`, `test_tr_number_card.py`, `test_transport_flow.py`, `test_transport_modes.py`. |

#### `modules/warehouse/` — the physical warehouse
| File | Use |
|---|---|
| `models.py` | Mapping for warehouse documents: gate entry, receipts (GRN), inspections, putaway, picklists, issues, consignments, handling units (packs), serial numbers, labels. |
| `service.py` | All warehouse logic: inward, GRN, QC, putaway, issue (splits, holds, FEFO), consignment, dispatch, acknowledgement. |
| `packing.py` | Packs on the shelf (handling units): shelving, repacking, settling packs after an issue. |
| `box_codes.py` | Items issued by the box: codes per box, holding and settling boxes, package trees. |
| `capacity.py` | Does it fit? Bin capacity by handling units on four gates (cube, weight, size, count). Warns, never blocks. |
| `storage_types.py` | The storage-type master (floor, rack, shelf, bin, cold room) and which kind may sit under which. |
| `unlocated.py` | Gives location-less stock a home ("Unlocated" location) when a warehouse starts using locations. |
| `audit_writeoff.py` | Stock-audit write-offs by unit, by code or by quantity. |
| `stock_edits.py` | Stock corrections (fix a wrong batch number or expiry after signing). |
| `stock_report.py` | Download stock by storage location. |
| `project_holds.py` | Setting stock aside for one project (Project Lots). |
| `trips.py` | Smart Load Planner and multi-drop trips. |
| `geocoding.py` | Offline matching of stocking points to map coordinates (GeoNames, HCM GPS). |
| `map_points.json` | Committed snapshot of settled map coordinates for stocking points. |
| `delivery_challan.py` | The Delivery Challan printed per dispatch. |
| `issue_labels.py` | Labels for what a posted issue sent or a site acknowledged. |
| `issue_trays.py` | Trays on an issue pick (tray number, quantity, codes). |
| `scan_links.py` | Signed links behind QR codes on printed labels. |
| `warranty.py` | Warranty per received serial/IMEI captured on the GRN. |
| `demand_pool.py` | Read-only view of outstanding quantities in the outward chain. |
| `enums.py`, `schemas.py`, `router.py` | Statuses and permission codes, shapes, endpoints. |
| `tests/` | 39 test files — capacity, code tree, codes travelling between points, delivery challan, FEFO, floor splits, GRN warranty, inspections, labels, material inward, putaway codes, QC split, stock report, storage types, trays, trip planner, and more. |

#### `modules/returns/` — sending stock back
| File | Use |
|---|---|
| `service.py` | Returns logic. A return is stored as a stock transfer with a reason, so it owns no tables. |
| `receiving.py` | The receiving desk's approval ladder, configured inside Returns. |
| `enums.py`, `schemas.py`, `router.py` | Return doc types, shapes, endpoints (`return.*` permissions). |
| `tests/` | `test_journey.py`, `test_receipt_rejections.py`, `test_return_flow_db.py`, `test_returns.py`. |

#### `modules/accounts/` — vendor payments
| File | Use |
|---|---|
| `models.py` | `acc_` tables: payments against PO milestones. |
| `service.py` | What each PO owes by milestone, recording payments and their approval. |
| `router.py`, `schemas.py` | Accounts desk endpoints. Test: `test_accounts.py`. |

#### `modules/alerts/` — popup copy
No tables. `service.py` holds the catalogue of every popup/confirm message so every
screen announces the same event the same way; `router.py` serves it; `schemas.py`
describes it. Test: `test_alerts.py`.

#### `modules/home/` — home dashboard
`service.py` builds the role-aware home dashboard (only sections the user has
permission for). No tables. `router.py`, `schemas.py`. Tests: `test_home.py`,
`test_home_highlights_schema.py`.

#### `modules/reports/` — read-only reports
| File | Use |
|---|---|
| `ledgers.py` | One declarative spec per report ledger (columns, filters, sorting, export). |
| `service.py` | One generic query builder for every ledger; Excel/CSV export. Read-only. |
| `traceability.py` | Type any document number, get the whole chain (indent → PO → GRN → issue …). |
| `attachments.py` | One register of every file attached to any document. |
| `enums.py`, `models.py` (no tables), `router.py`, `schemas.py` | Keys, shapes, endpoints. Test: `test_reports.py`. |

#### `modules/integrations/` — connections with other systems
| File | Use |
|---|---|
| `service.py` | The API console: register client apps, issue keys, define endpoints, preview, usage. |
| `store.py` | Keeps console configuration as JSON in `sys_settings` (no tables of its own). |
| `security.py` | API-key issue/verify, rate limiting, call log. |
| `introspect.py` | Reads the live database schema to build API endpoints from the screen. |
| `webhooks.py` | Inbound webhooks: who may push data in and what happens to it. |
| `activity.py` | One activity log of everything on every integration (read-only). |
| `platform_links.py` | Health of the systems this app connects out to (HCM, mail, …). |
| `enums.py`, `models.py` (no tables), `router.py`, `schemas.py` | Vocabulary, shapes, endpoints. |
| `adapters/aims/` | AIMS (asset system): `outbox.py` records an event with a stock movement and delivers it after commit; `router.py` console routes; test `test_aims.py`. |
| `adapters/cams/` | B-CAMS (field system): `ingest.py` receives signed writes, `apply.py` turns field events into stock movements, `reads.py` 14 read feeds, `docs.py` connection docs, `enums.py`, `schemas.py`, `router.py`; test `test_cams.py`. |
| `tests/` | `test_hcm_webhook.py`, `test_integrations.py`. |

### C.2.8 `backend/tests/` — whole-system tests
| File | Use |
|---|---|
| `test_health.py` | The `/health` endpoint answers. |
| `test_exceptions.py` | Every error comes back in the one standard shape. |
| `test_models_smoke.py` | Every model can be created in the database. |
| `e2e/test_full_flow.py` | End-to-end: indent → approval → PO → GRN → stock → issue. |

### C.2.9 `backend/scripts/` — maintenance and setup scripts

All are run as `python -m scripts.<name>` from `backend/`. Most are **idempotent**
(safe to run twice) and many only preview changes unless given `--apply`.

**Setting up a database**
| Script | Use |
|---|---|
| `bootstrap.py` | **The main one.** Brings any database (empty or behind) up to this code: Alembic upgrade, create missing tables/columns/indexes, seed permissions/roles/menu, provision modules, create `admin`. Run after every pull. |
| `wait_for_db.py` | Waits for MySQL to be ready before migrations run in a container. |
| `sync_schema.py` | Adds every missing table and column to match the models. |
| `seed.py` | Development seed (demo users, roles, menu tree, sample data). Blocked unless `ALLOW_DEMO_DATA=true`. |
| `seed_foundation.py` | Foundation seed: permissions, roles, menu. |
| `seed_demo_items.py` | Creates 20 demo items with all their required masters. |
| `seed_test_stock.py` | Puts opening stock in the central warehouse for testing. |
| `seed_payment_terms.py` | Seeds standard payment terms. |
| `create_admin_login.py` / `create_admin_login_standalone.py` | Creates the local `admin` login (with or without the virtual env). |
| `apply_admin_masters.py`, `apply_item_master_expansion.py` | Apply DB-team DDL for admin/masters and the item master expansion. |

**Provisioning menus, permissions and approval flows on a live database**
`provision_pages.py`, `provision_reports.py`, `provision_warehouse.py`,
`provision_approval_flow.py`, `provision_approvals_config.py`,
`provision_employee_portal.py`, `provision_workflow_ui.py` — each adds a module's or
screen's permissions and menu rows **without** deleting anything else.
`setup_access.py`, `grant_profile_access.py` — job-profile access and approval ladders
for the rollout. `setup_indent_flow.py`, `setup_inventory_flow.py` — define the indent
and inventory flows as data. `set_return_approval_ladder.py`,
`set_return_receiving_ladder.py` — set the returns ladders. `fix_approval_chains.py`,
`repair_company_ladders.py` — repair ladders that pointed at one person or nobody.
`scan_rbac.py`, `rbac_export_apply.sql` — inspect and apply role/permission exports.

**HCM**
`hcm_cutover.py` (move to the rebuilt HCM feed), `hcm_clean_slate.py` (destructive:
keep only the new HCM org), `scrub_hcm_pii.py` (remove sensitive fields from stored HCM
payloads).

**Data repair / one-off back-fills** (history fixes, not daily jobs)
`backfill_codes_and_prices.py`, `backfill_dispatch_destinations.py`,
`backfill_item_brands.py`, `backfill_mr_needed_by.py`, `backfill_shipped_units.py`,
`carry_project_onto_issues.py`, `consolidate_item_brands.py` (merge items sharing a
code), `hold_open_direct_issues.py`, `inventory_reconcile.py`,
`land_dispatched_packages.py`, `place_unlocated_stock.py`, `recode_master_codes.py`,
`repair_item_masters.py`, `repair_uncredited_dispatches.py`, `reseat_unit_codes.py`,
`reset_uninspected_qc_lines.py`, `setup_container_usage.py`, `stock_markapur_mdp.py`,
`sync_po_receipts.py`, `sync_split_issues.py`, `unatom_packs.py`. Each file's top
comment explains the exact gap it fixes.

**Map and exports**
`export_map_points.py` / `import_map_points.py` (stocking-point coordinates to/from
`map_points.json`), `export_master_catalogue.py` (masters to Excel).

**Load testing (on a cloned database only)**
`clone_for_loadtest.py`, `seed_loadtest_items.py`, `seed_loadtest_users.py`,
`loadtest_integrity.py` (checks data is still correct after a load test).

---

## C.3 `frontend/` — the web application

### C.3.1 Files directly in `frontend/`

| File | Use |
|---|---|
| `package.json` / `package-lock.json` | Lists every library and its exact installed version; defines `npm run dev`, `build`, `test`. |
| `vite.config.ts` | Vite settings: React plugin, Tailwind plugin, the `@` path alias to `src/`, and the dev proxy from `/api` to the backend. |
| `vitest.config.ts` | Test settings (jsdom browser simulation, setup file). |
| `tsconfig.json` / `tsconfig.node.json` | TypeScript compiler settings for the app and for config files. |
| `hero.ts` | The HeroUI theme: colours, radii, light and dark palettes. Only the lead edits it. |
| `index.html` | The single HTML page the React app mounts into. |
| `nginx.conf` | Production web server: serves the built files, gzip compression, login rate limits, proxies `/api` to the backend. |
| `Dockerfile` | Two-stage build: Node builds the app, nginx serves it. |
| `.dockerignore` / `.gitignore` | Files left out of the Docker build / Git. |

### C.3.2 `frontend/public/` — static files served as-is
* `favicon.ico`, `favicon-16/32/48/64/192/512.png`, `apple-touch-icon.png` — browser
  and phone icons.
* `rbac/` — 13 screenshots (e.g. `indent.create.png`, `po.approve.png`,
  `page.wh_issues.png`) shown in the permission screens so an admin can *see* what a
  permission unlocks.

### C.3.3 `frontend/src/` — top level
| File | Use |
|---|---|
| `main.tsx` | Starts React: sets up React Query, the router, the HeroUI provider, auth and alerts, then renders `App`. |
| `App.tsx` | Every route (URL → screen) in the app, including redirects for retired paths and the separate supplier and carrier portals. |
| `index.css` | Tailwind import, design tokens (colours, spacing), dark mode, print styles. |
| `vite-env.d.ts` | Type hints for Vite features. |
| `assets/` | Images: `bavya-logo.png`, `bavya-glyph.png`, `scm-mark.png` (brand), `login-hero.png`, `supply-chain-center.png`, `courier.png` (login artwork). |
| `test/setup.ts` | Runs before every frontend test (adds jest-dom matchers, browser shims). |

### C.3.4 `frontend/src/pages/` — app-level screens
| File | Use |
|---|---|
| `LoginPage.tsx` | Sign-in screen. |
| `AuthShell.tsx` | The shared look of every signed-out screen (login, forgot, reset). |
| `PasswordResetPages.tsx` | "Forgot password" and "choose a new password" screens. |
| `BavyaSsoErrorPage.tsx` | Shown when an SSO pass from bhsdb.in is refused. |
| `BrandMark.tsx`, `BrandOrbit.tsx` | The animated brand artwork (supply-chain ring) on the login screen. |
| `DashboardPage.tsx` | Compatibility export pointing to the Home module. |
| `ProfilePage.tsx` | The signed-in person's profile (read-only, from HCM). |
| `NotFoundPage.tsx` | Friendly page for a URL with no screen behind it. |

### C.3.5 `frontend/src/shared/` — used by every module (lead-owned)

**`shared/api/`**
* `client.ts` — the one axios client: base URL, token, and turning every error into one message.
* `errors.ts` — turns any failure into a sentence a storekeeper can read (`errors.test.ts` tests it).
* `listEvery.ts` — pages through a list endpoint to load every row for dropdowns (`listEvery.test.ts`).
* `notifications.ts` — reads the signed-in person's notifications.

**`shared/auth/`**
* `AuthContext.tsx` — holds the logged-in user, permissions, menu and position; login/logout.
* `bavyaSso.ts` — browser half of the Bavya SSO sign-in.
* `scopedGrants.ts` — scoped stock-transfer permissions as screens see them.

**`shared/layout/`**
* `AppLayout.tsx` — the app shell: left rail (modules), header, tabs, content area.
* `ModuleTabs.tsx` — the one tab strip every module uses for its sub-pages.
* `NotificationBell.tsx` — the bell, polling unread count and opening on new arrivals.
* `notificationArrivals.ts` — rules for when the bell opens itself and desktop pop-ups show.
* `icons.tsx` — maps menu icon names from the server to icon components.
* `tests/` — layout tests.

**`shared/components/`** — the design system (import from `@/shared/components`)
* `index.ts` — the one place modules import UI from.
* `ui.tsx` — base kit: `Button`, `Card`, `StatCard`, `PageHeader`, `Input`, `Select`, `Field` and friends.
* `ResponsiveList.tsx` — every list screen: a table on desktop, cards on phones, paging.
* `StatusPill.tsx` — coloured status chip for any document status.
* `Can.tsx` — shows children only if the user has a permission (UX only; server is the real gate).
* `FilterBar.tsx`, `FilterMenu.tsx`, `filterChrome.ts` — the shared filter strip and its look.
* `KpiStrip.tsx` — clickable KPI tiles at the top of screens.
* `Stepper.tsx` — the document progress rail.
* `SubNav.tsx` — sub-navigation under a page header.
* `FormActions.tsx` — action bar at the foot of document forms.
* `Feedback.tsx`, `Alert.tsx`, `Toast.tsx`, `notice.tsx` — error, empty, confirm, inline alerts and toast notifications.
* `NotificationItem.tsx` — one notification row (bell and notifications page).
* `DocumentNumberCard.tsx` — the number card at the top of document forms.
* `DocumentScopeStrip.tsx` — read-only organisation/project strip for documents without a card.
* `QuantityInput.tsx`, `QuantityChanges.tsx` — quantity box that refuses invalid input; history of quantity changes.
* `PackageCheckModal.tsx` — check goods package by package (outward QC and receiving).
* `PrintTemplate.tsx`, `companyProfile.ts` — the printed-document sheet and letterhead.
* `SharedAttachmentViewer.tsx` — one file viewer for every document type.
* `SourceRef.tsx` — shows the document this document came from.
* `ResponsiveGrid.tsx`, `ScrollBox.tsx` — layout helpers for phones and wide tables.
* `AppSplash.tsx` — full-screen loading while the user profile loads.
* `Placeholder.tsx` — stand-in for screens not yet built.
* `optionWindow.ts` — draws only the first 100 options of a long dropdown.
* `tones.ts` — the pastel button colour set.
* `useAction.ts` — a save hook that shows success or the reason for failure, once.
* Test files beside them: `FilterMenu.test.tsx`, `NotificationItem.test.tsx`,
  `PackageCheckModal.test.ts`, `ResponsiveList.test.tsx`, `Select.test.tsx`,
  `SubNav.test.tsx`, `Toast.test.tsx`, `useAction.test.tsx`.

**`shared/packing/`** — pack hierarchies on screen
* `packing.ts` — screen copy of the backend packing arithmetic.
* `components.tsx` — pack quantity cell, breakdown editor, hierarchy ladder.
* `packChecks.ts` — checking a breakdown pack by pack (GRN, receipt).
* `api.ts` — loads pack options for items. `index.ts` — exports.

**`shared/hooks/`** — `useDebouncedValue.ts` (wait for typing/scanning to stop),
`usePageSize.ts` (rows-per-page remembered per screen), `useUomDecimals.ts` (decimal
places per unit).

**Other `shared/` files**
* `combination/index.tsx` — shows/picks an item's brand · variant · model.
* `datetime.ts` — all dates in Indian Standard Time.
* `documentNumber.ts`, `useDocNumberScope.ts` — data and rules behind the number card.
* `numberGuard.ts` — quantity boxes refuse what the server would refuse.
* `quantity.ts` — split a quantity across requests (mirror of backend `uom.py`).
* `format.ts`, `exportUtils.ts` — formatting (e.g. PO revision numbers) and CSV export.
* `clipboard.ts` — copy text even on plain-HTTP LAN deployments.
* `errorLogging.tsx` — catches and reports screen crashes.
* `theme.ts` — dark mode switch.
* `truncationTitles.ts` — full text on hover for cut-off text.
* `version.ts` — which build of the app is running.
* `types.ts` — shared TypeScript types.
* `tests/` — tests for the shared helpers.

### C.3.6 `frontend/src/modules/` — one folder per business module

Every module mirrors its backend module and has the same parts:

| Part | What it holds |
|---|---|
| `api.ts` | Functions that call the backend endpoints of this module |
| `types.ts` | TypeScript types matching the backend schemas |
| `pages/` | Full screens (one per route) |
| `components/` | Pieces used by this module's screens |
| `tests/` | Vitest tests for this module |
| `index.ts` | (some modules) the public exports used by `App.tsx` |

Below, every module and its files.

#### `modules/home/`
* `pages/HomePage.tsx` — role-aware home dashboard. `api.ts`, `types.ts`, `tests/`.

#### `modules/indents/` — raising and tracking requests
**Pages:** `DashboardPage.tsx` (indent overview with charts), `ListPage.tsx` (all
indents), `FormPage.tsx` (raise/edit an indent or STR), `DetailPage.tsx` (one indent,
its status and actions), `BoardPage.tsx` (board view by stage), `JourneyPage.tsx`
(end-to-end journey of an indent), `PrintPage.tsx` (A4 printable indent),
`AcknowledgementsPage.tsx` / `AcknowledgementDetailPage.tsx` (confirm receipt stop by
stop, with item photos), `NotificationsPage.tsx`, `ReportsPage.tsx`,
`IndentMastersPage.tsx` (BOMs and item eligibility).
**Components:** `FlowStepper.tsx` (progress rail), `IndentStatusBadge.tsx` /
`IndentSummaryStatusBadge.tsx` (status and who it waits on), `IndentFilterBar.tsx`,
`IndentModuleHeader.tsx`, `IndentsNav.tsx`, `ItemCombobox.tsx` (item search box),
`ChooseBomModal.tsx` (fill the form from a BOM), `ReturnTargetSelect.tsx` (which step
to send back to), `StatusBreakdownChart.tsx`, `StrRoute.tsx` (STR from → to),
`TrayChips.tsx`, `TripDeliveryCard.tsx` / `tripLeg.ts` (shared-truck delivery info),
`acknowledgementParts.tsx`, `DirectIssueAcknowledgements.tsx`, `IndentBookmarkButton.tsx`,
`PaginatedResults.tsx`.
**context/:** `IndentFilterContext.tsx` and the `*UrlState.ts` files keep filters in the
URL so a link reopens the same view.
**Helpers:** `ackPaths.ts`, `approvalRefresh.ts`, `receiptRefresh.ts`, `buttonTones.ts`,
`companyProfile.ts`, `constants.ts`, `dateTime.ts`, `displayFormat.ts`,
`journeyModel.ts`, `notificationReads.ts`, `statusPalette.ts`, `api.ts`, `types.ts`.
**tests/:** 18 test files.

#### `modules/approvals/` — the approver's desk
**Pages:** `OverviewPage.tsx` (workload dashboard), `ApprovalsPage.tsx` (inbox),
`IndentApprovalReviewPage.tsx` (review and decide one indent), `MyDecisionsPage.tsx`,
`DecisionLedgerPage.tsx`, `ConsolidationPage.tsx` / `ConsolidationDetailPage.tsx` /
`ConsolidationItemPage.tsx` / `ConsolidationIssuePage.tsx` (many indents grouped by
item, and serving them from stock), `CorrectionPage.tsx`, `ReportsPage.tsx`.
**Components:** `ApprovalPulse.tsx`, `HistoryTimeline.tsx`, `IssueFromStockPanel.tsx`,
`StrSourcePanel.tsx`, `OfficeStockNote.tsx`, `MonthlyCycleLedger.tsx`,
`PriorityFilter.tsx`, `Pager.tsx`, `ledgerParts.tsx`.
**Helpers:** `consolidationDecisions.ts`, `consolidationLines.ts`, `cycleIndentLines.ts`,
`docTypes.ts`, `documentRoutes.ts`, `filters.ts`, `quantityRules.ts`,
`reportAnalytics.ts`, `strDecision.ts`, `api.ts`, `types.ts`, `index.ts`. **tests/:** 12 files.

#### `modules/inventory/` — stock
**Pages:** `OverviewPage.tsx`, `FulfilmentDeskPage.tsx` (To allocate / To approve
tabs), `FulfillmentQueuePage.tsx`, `FulfilmentBatchPage.tsx`, `AllocationPage.tsx`,
`AllocationApprovalsPage.tsx` / `AllocationApprovalDetailPage.tsx` /
`AllocationCycleApprovalPage.tsx`, `MaterialRequestsPage.tsx` /
`MaterialRequestFormPage.tsx` / `MaterialRequestDetailPage.tsx`,
`StockAuditFormPage.tsx` (stock audit write-off), `StockEditsPage.tsx` (stock
corrections), `StockingPointsPage.tsx`, `LabelsPage.tsx`, `InventoryMastersPage.tsx`,
`ItemDemandPage.tsx` (retired placeholder).
**Components:** views for each stock tab — `StockBalanceView.tsx`,
`StockLedgerView.tsx`, `StockTransferView.tsx`, `StockAdjustmentsView.tsx`,
`StockReplenishmentView.tsx`, `StockValuationView.tsx`; `TransferAcknowledgements.tsx`;
`UnitsPanel.tsx` (units in a lot); `WriteOffPicker.tsx`; `ClaimsPanel.tsx` /
`MRClaimsPanel.tsx` (who else wants this stock); `MRCorrectionForm.tsx`;
`BoxLabelsPanel.tsx` / `IssueLabelsPanel.tsx` (label printing); `BatchDemandView.tsx`;
`OverviewCharts.tsx`; `DetailSheet.tsx`; `FilterBar.tsx`; `PageStates.tsx`;
`StockEditRecordsModal.tsx`; `warrantyCell.tsx`.
**Helpers:** `auditPick.ts`, `warehouseTiers.ts`, `hooks/useDebouncedValue.ts`,
`api.ts`, `types.ts`. **tests/:** 7 files.

#### `modules/procurement/` — buying
**Pages:** `ProcurementOverviewPage.tsx`, `ProcurementDemandPoolPage.tsx`,
`ProcurementLedgerPage.tsx`, `MRConsolidationPage.tsx`, `RequisitionListPage.tsx` /
`RequisitionFormPage.tsx` / `RequisitionDetailPage.tsx`,
`PurchaseConsolidationListPage.tsx` / `...FormPage.tsx` / `...DetailPage.tsx` (purchase
sheets), `RFQListPage.tsx` / `RFQFormPage.tsx` / `RFQDetailPage.tsx`,
`QuotationListPage.tsx` / `QuotationDetailPage.tsx`, `PriceComparePage.tsx` (compare and
award), `POListPage.tsx` / `POFormPage.tsx` / `PODetailPage.tsx` / `POPrintPage.tsx`,
`SuppliersPage.tsx`, `SupplierAccountsPage.tsx`, `ProcurementMastersPage.tsx`.
**Components:** `DetailKit.tsx` (common document page layout), `ApprovalTrail.tsx`,
`ActionButton.tsx`, `LinePicker.tsx`, `OrgFields.tsx`, `POHeaderFields.tsx`,
`POAddressesTerms.tsx`, `PODeliverTo.tsx`, `ShippingAddressPicker.tsx`,
`POLinePacking.tsx`, `PackOrderRow.tsx`, `PackChangesPanel.tsx`, `POPaymentsPanel.tsx`,
`POApprovalChat.tsx`, `POCorrectionForm.tsx`, `QuotationChat.tsx`,
`QuotationComparison.tsx`, `QuoteChangeRequestModal.tsx`, `QuotePriceTrail.tsx`,
`ProcurementKpis.tsx`, `PickBox.tsx`, `SelectAllBar.tsx`.
**Helpers:** `orgScope.ts`, `bankDetails.ts`, `poStatus.ts`, `urlFilters.ts`, `api.ts`,
`types.ts`. **tests/:** 6 files.

#### `modules/supplier/` — the supplier portal (outside users)
`SupplierLayout.tsx` (portal shell), `VendorBell.tsx` (vendor notifications),
`status.ts` (statuses in the vendor's words).
**Pages:** `SupplierLoginPage.tsx`, `SupplierPasswordPage.tsx` (first-login password
change), `SupplierRFQListPage.tsx` / `SupplierRFQDetailPage.tsx` (quote on tenders),
`SupplierPOListPage.tsx` / `SupplierPODetailPage.tsx` (orders, despatch notes,
invoices), `SupplierReturnListPage.tsx` / `SupplierReturnDetailPage.tsx`,
`SupplierProfilePage.tsx`.
**Components:** `DespatchNoteCard.tsx`, `DespatchPacking.tsx`, `SupplierItemPacking.tsx`.

#### `modules/warehouse/` — the physical warehouse
**Pages (transactions):** `MaterialInward.tsx` (gate entry), `ReceiptForm.tsx` / `GRN.tsx`
(goods receipt), `QualityInspection.tsx` / `QualityInspectionForm.tsx` /
`OutboundQualityInspectionForm.tsx`, `Putaway.tsx` / `PutawayForm.tsx`,
`Picklist.tsx` / `PicklistForm.tsx`, `MaterialIssues.tsx` / `MaterialIssueForm.tsx`,
`CodeAssignmentScreen.tsx` (name units on a pick), `Consignments.tsx` /
`ConsignmentForm.tsx`, `Dispatch.tsx` / `DispatchForm.tsx` (retired, kept on disk),
`AcknowledgeDelivery.tsx`, `StockMovements.tsx` / `StockMovementForm.tsx` /
`StockMovementDetail.tsx`, `StockSegregation.tsx` (lots, project lots, repack),
`PurchaseReturns.tsx` / `PurchaseReturnForm.tsx` / `PurchaseReturnDetail.tsx`,
`WarehouseDashboard.tsx`, `WarehouseDemandPoolPage.tsx`, `WarehouseNotifications.tsx`,
`WarehouseReports.tsx`, `TransactionsLayout.tsx`, `ScanView.tsx` /
`PublicConsignmentScanPage.tsx` (what a scanned QR label is).
**Print pages:** `GRNPrintPage.tsx`, `InspectionPrintPage.tsx`, `PutawayPrintPage.tsx`,
`PicklistPrintPage.tsx`, `MaterialIssuePrintPage.tsx`, `ConsignmentPrintPage.tsx`,
`DispatchPrintPage.tsx` (gate pass), `StockMovementPrintPage.tsx`.
**pages/masters/:** `MastersLayout.tsx`, `Warehouses.tsx` / `WarehouseForm.tsx` /
`WarehouseDetail.tsx`, `BinForm.tsx` (storage location), `FloorPlan.tsx` (location tree),
`StorageTypes.tsx`.
**Components (62):** grouped by job —
* *Documents and forms:* `DocumentList.tsx`, `DocumentMeta.tsx`, `LinesEditor.tsx`,
  `LinkedDocuments.tsx`, `Timeline.tsx`, `AttachmentsPanel.tsx`, `FilterBar.tsx`,
  `Lookup.tsx`, `SearchPicker.tsx`, `ChangedElsewhereBanner.tsx`.
* *Locations and capacity:* `BinTree.tsx`, `LocationPicker.tsx`, `LocationTrail.tsx`,
  `CapacityMeter.tsx`, `UnlocatedStockCard.tsx`, `StockReportPanel.tsx`.
* *Receiving and QC:* `ReceiptLinePacking.tsx`, `ReceiptRouting.tsx`,
  `NewPutawayModal.tsx`, `QcVerdict.tsx`, `QcLifecycleTab.tsx`,
  `RejectedQuantitiesTab.tsx`, `UnitReadingsSection.tsx`, `SerialNumbersModal.tsx`,
  `UnitCodesModal.tsx`, `WarrantyParts.tsx`, `warrantyDraft.ts`, `warrantyExcel.ts`.
* *Issue desk:* `IssueSplitEditor.tsx`, `IssueTypeTiles.tsx`, `ItemPicker.tsx`,
  `ItemStockCard.tsx`, `SourcePicker.tsx` (batch and location pickers),
  `IssuePickPacking.tsx`, `IssuePickTrays.tsx`, `trayPlan.ts`, `PackagePickerModal.tsx`,
  `BoxCodesModal.tsx`, `SplitFamilyCard.tsx`, `StoContextCard.tsx`, `TrackingBadge.tsx`.
* *Packing:* `PackModal.tsx`, `PackSelector.tsx`, `RepackDialog.tsx`, `ProjectLotsTab.tsx`.
* *Consignment and dispatch:* `ConsignmentIdentityCard.tsx`, `ConsignmentStatusPill.tsx`,
  `MultiIssuePanel.tsx`, `DispatchScheduleField.tsx`, `deliveryWindow.ts`,
  `ScheduleDate.tsx`, `TransferContextStrip.tsx`, `transferFacts.ts`.
* *Labels:* `DocLabelsDialog.tsx`, `LabelPrint.tsx`, `LabelSticker.tsx`,
  `UnitCodeLabels.tsx`, `unitSerial.ts`.
* *Purchase returns:* `PurchaseReturnDossier.tsx`, `PurchaseReturnLeg.tsx`,
  `SendToVendorWizard.tsx`.
* *Addresses:* `ShippingAddressList.tsx`.
**Helpers:** `issueSplits.ts` (one item over several bins), `packPick.ts` (package pick
suggestions), `codeLabels.ts`, `docLabels.ts`, `qcSummary.ts`, `qcUnits.ts`,
`receiptBatches.ts`, `storageTypes.ts`, `usePointLabel.ts`, `format.ts`, `api.ts`,
`types.ts`, `index.tsx`. **tests/:** 22 files.

#### `modules/logistics/` — the outward leg
**Pages:** `LogisticsOverviewPage.tsx`, `DispatchPage.tsx` (queue) /
`DispatchConfirmPage.tsx` (choose mode and provider, one press),
`TransportRequestsPage.tsx` (Shipments register), `TransportFormPage.tsx`,
`TransportDetailPage.tsx`, `ProviderSelectionPage.tsx` (tender and award),
`LogisticsActivityPage.tsx` (Activity Ledger), `SmartLoadPlannerPage.tsx` /
`TripConsolePage.tsx` (multi-drop trips), `GatePassPrintPage.tsx`,
`DeliveryChallanPrintPage.tsx`, `LogisticsVendorsPage.tsx`, `LogisticsMastersPage.tsx`,
`GRNListPage.tsx`, `IssuesPage.tsx`, `StockPage.tsx` (older original-build screens).
**portal/** (carrier portal): `CarrierLayout.tsx`, `CarrierLoginPage.tsx`,
`CarrierJobsPage.tsx`, `CarrierJobPage.tsx`, `CarrierAckPage.tsx`,
`CarrierTripStops.tsx`, `portalUi.tsx`.
**Components:** `ApMap3D.tsx` with `apGeo.ts`, `apMapCanvas.ts`, `apMapData.ts`
(generated Andhra Pradesh map data — do not edit), `apTerrain.ts`, `mapQuality.ts`;
`PlannerSuggestions.tsx`, `RouteComposer.tsx`, `plannerRoute.ts`, `PlannerModals.tsx`,
`TripStops.tsx`, `tripCopy.ts`, `tripLoad.ts`; `CarrierComparison.tsx`;
`FlowStepper.tsx`; `ManifestTable.tsx`, `manifestView.ts`; `ShipmentTimeline.tsx`;
`GatePassNumberField.tsx`, `gatePassFields.ts`, `gatePassPackages.ts`;
`HandoverCustody.tsx`; `OwnVehicleCrew.tsx`, `OwnVehicleTrip.tsx`, `crew.ts`;
`OptionTiles.tsx`, `transportIcons.tsx`, `modeCopy.ts`; `consignmentToLines.ts`;
`challanFormat.ts`; `SearchField.tsx`; `validate.ts`; `vehicleLabel.ts`.
**Helpers:** `transportTypes.ts`, `types.ts`, `api.ts`, `index.ts`. **tests/:** 12 files.

#### `modules/returns/` — returns
**Pages:** `ReturnsOverviewPage.tsx`, `ReturnsListPage.tsx`, `ReturnFormPage.tsx`,
`ReturnDetailPage.tsx`, `DecisionQueuePage.tsx`, `ReturnJourneyPage.tsx`,
`ReturnTrailPage.tsx`, `PurchaseReturnsPage.tsx`, `ReceivingConfigPage.tsx`.
**Components:** `FormSection.tsx`, `ReturnLinesEditor.tsx`, `ReasonRowsEditor.tsx`,
`LineReasons.tsx`, `SubmitChecklist.tsx`, `NextStepsCard.tsx`, `RaiserStrip.tsx`,
`ReturnStepper.tsx`, `ApprovalFlowPanel.tsx`, `ApprovalTrail.tsx`, `DecisionPanel.tsx`,
`LogisticsPanel.tsx`, `ReceiptModal.tsx`, `AwaitingReceiptPanel.tsx`,
`CertificatePanel.tsx`, `AttachmentsPanel.tsx`, `RelatedDocumentsSection.tsx`,
`DetailChrome.tsx`, `TrailChrome.tsx`, `RaisedDateFilter.tsx`, `ReturnsNav.tsx` (retired).
**Helpers:** `constants.ts`, `dateTime.ts`, `documentLinks.ts`, `journeyModel.ts`,
`origin.ts`, `reasonRows.ts`, `trailModel.ts`, `api.ts`, `types.ts`, `index.ts`.
**tests/:** 10 files.

#### `modules/accounts/` — vendor payments
`pages/VendorPaymentsPage.tsx`; components `PaymentSchedule.tsx`,
`RecordPaymentModal.tsx`, `DocumentFiles.tsx`; `paymentRules.ts`, `api.ts`, `types.ts`; `tests/`.

#### `modules/masters/` — master data
`pages/MastersPage.tsx` hosts the tabs. **tabs/:** `itemTabs.tsx`, `attributeTabs.tsx`,
`brandFamilyTabs.tsx` (brand → variant → model), `bomTabs.tsx`, `eligibilityTabs.tsx`,
`locationTabs.tsx`, `orgDirectoryTabs.tsx`, `packagingTabs.tsx`, `uomTabs.tsx`,
`vendorTabs.tsx`, `common.tsx`, `constants.ts`. **Components:** `MasterCrud.tsx`
(generic list/form), `BulkBar.tsx` + `ImportReview.tsx` (Excel template/export/import),
`ItemMasterTab.tsx`, `ItemBrandsPanel.tsx`, `BrandItemMappingPanel.tsx`,
`VendorMappingPanel.tsx`, `PaymentPlanEditor.tsx`, `ShippingAddressesEditor.tsx`.
`paymentPlan.ts`, `api.ts`, `types.ts`; `tests/` (4 files).

#### `modules/admin/` — settings administration
**Pages:** `AdminPage.tsx`, `ApprovalFlowPage.tsx` / `ChainEditorPage.tsx` (who signs
what), `FallbackLogPage.tsx`, `RulesPage.tsx`, `PoliciesPage.tsx`, `NumberingPage.tsx`,
`NotificationsPage.tsx`, `MailPage.tsx`, `AuditPage.tsx`, `AppLogsPage.tsx`,
`OrgMastersPage.tsx`. **Components:** `StepList.tsx` (drag-to-order chain),
`PostsDrawer.tsx`, `JourneyPanel.tsx`. **Helpers:** `ruleLanguage.ts`,
`workflowLanguage.ts`, `syncOutcome.ts`, `api.ts`, `types.ts`. **tests/:** 8 files.

#### `modules/rbac/` — users and access
**Pages:** `UsersPage.tsx`, `GroupsPage.tsx`, `JobProfilesPage.tsx`. **Components:**
`PermissionMatrix.tsx`, `AccessLookup.tsx` (who can do X / what can Y do),
`ReportingView.tsx`. `api.ts`, `types.ts`, `tests/`.

#### `modules/settings/` — system settings
**Pages:** `SettingsPage.tsx`, `MonthlyIndentPage.tsx`, `CodeFormatsPage.tsx`.
**Components:** `MonthRibbon.tsx`, `ReminderEditor.tsx`. `monthlyIndentPlan.ts`,
`api.ts`, `types.ts`, `tests/`.

#### `modules/reports/` — reports
**Pages:** `LedgerPage.tsx`, `TraceabilityPage.tsx`, `LiveTrackingPage.tsx`,
`AttachmentsReportPage.tsx`. **Components:** `LedgerToolbar.tsx`, `SavedViews.tsx`,
`cells.tsx`, `AttachmentThumb.tsx`. **Helpers:** `savedViews.ts`,
`liveTrackingModel.ts`, `attachmentsApi.ts`, `attachmentsTypes.ts`, `api.ts`,
`types.ts`, `index.ts`. `tests/`.

#### `modules/integrations/` — API console
**Pages:** `ApiClientsPage.tsx`, `ApiClientDetailPage.tsx`, `WebhookDetailPage.tsx`,
`ActivityEventPage.tsx`, `PlatformLinksPage.tsx`. **Components (23):**
`ClientFormModal.tsx`, `KeysPanel.tsx`, `SecretRevealSection.tsx`, `EndpointsPanel.tsx`,
`ColumnPicker.tsx`, `JoinEditor.tsx`, `UsagePanel.tsx`, `WebhooksPanel.tsx`,
`WebhookFormModal.tsx`, `WebhookReceivedPanel.tsx`, `WebhookDocsPanel.tsx`,
`EventPicker.tsx`, `ConnectionDocsPanel.tsx`, `ActivityLog.tsx`, `ActivityChrome.tsx`,
`AimsPanel.tsx`, `CamsPanel.tsx`, `CamsDocsPanel.tsx`, `CamsReceivedPanel.tsx`,
`Health.tsx`, `Explain.tsx`, `Copyable.tsx`, `DatePresetFilter.tsx`.
**Helpers:** `camsEvents.ts`, `snippets.ts`, `api.ts`, `types.ts`, `index.ts`. `tests/`.

#### `modules/alerts/` — popups and confirms
`AlertProvider.tsx` (mounts the dialog host), `alerts.ts` (`alerts.confirm(...)` API),
`useAlert.ts`, `store.ts` (alert queue), `catalog.ts` (local copy of server wording),
`apiAlerts.ts` (network/session failures), `components/AlertDialog.tsx`,
`components/AlertHost.tsx`, `api.ts`, `types.ts`, `index.ts`; `tests/`.

#### `modules/notifications/`
`pages/NotificationsPage.tsx` — the signed-in person's full notification inbox.

---

## C.4 `deploy/` — server deployment

| File | Use |
|---|---|
| `deploy-scm-erp3.sh` | Deploys the app on the company server: pulls code, backs up the database, applies migrations (asks first unless `-y`), rebuilds and restarts containers. |
| `backup.sh` | Scheduled `mysqldump` backup run by the `backup` container; keeps a rotation of dumps. |
| `mysql.cnf` | MySQL tuning: `max_connections` 500, buffer pool, slow query log, 30-second statement timeout. |

## C.5 `scripts/` — developer helpers (Windows PowerShell)

| File | Use |
|---|---|
| `start-dev.ps1` | Starts the backend and frontend dev servers in the background, waits until both answer, records their process ids. |
| `stop-dev.ps1` | Stops the dev servers started by `start-dev.ps1`. |
| `dev-common.ps1` | Shared helpers for both scripts (paths, port-to-process lookup, run-state file, the one "stop" routine). |

---

## Appendix 1 — Running the project (short version)

**Backend** (from `backend/`):
```
py -3.11 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
copy .env.example .env            # then set DATABASE_URL, SECRET_KEY, HCM_*
.venv/Scripts/python -m scripts.bootstrap
.venv/Scripts/python -m uvicorn app.main:app --reload --reload-dir app
.venv/Scripts/python -m pytest
```

**Frontend** (from `frontend/`):
```
npm install
npm run dev        # http://localhost:5173
npm run build
npm test
```

**Full stack in Docker** (from the root): fill `.env.deploy` from
`.env.deploy.example`, then `docker compose up -d --build`.

## Appendix 2 — Glossary

| Term | Meaning |
|---|---|
| Indent | A request for material raised by a field user. |
| STR | Stock Transfer Request — an indent that names a source stocking point. |
| STO | Stock Transfer Order — a move of stock between two points. |
| MR | Material Request — the shortfall stock could not cover, sent to procurement. |
| RFQ | Request for Quotation sent to suppliers. |
| PO | Purchase Order. |
| GRN | Goods Receipt Note — what was actually counted off the vehicle. |
| QC | Quality inspection (incoming or outgoing). |
| Putaway | Moving received goods from the floor into a storage location. |
| Issue | Taking stock off the shelf for an indent, transfer or direct use. |
| Consignment | Issued goods packed for one dispatch. |
| LIP / MDP | Local Inventory Point / Main Distribution Point — lower tiers of stocking points below the main warehouse. |
| FEFO | First Expiry, First Out — oldest-expiring batch is used first. |
| HCM | The company HR system; SCM mirrors its employees, positions and offices. |
| Ladder | The configured order of ranks/posts that approve a document type for a project. |
| Handling unit | A physical pack on the shelf (box, carton, strip) with its own code. |
| RBAC | Role-Based Access Control — who may see which screen and press which button. |

---

*End of document — prepared 12 November 2026.*
