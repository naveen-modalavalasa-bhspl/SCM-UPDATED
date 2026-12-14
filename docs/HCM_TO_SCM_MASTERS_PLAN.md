# Plan: moving HCM data into SCM-owned masters

**Status:** proposal, not built yet. Written 2026-12-14.

**Why:** SCM is switching to a new people application. It will send only six things:
**employee id, name, designation (role), reports-to, office id and office name.**
Today the HCM API key sends a lot more, and SCM uses much of it: approval ladders,
stocking points, SACs, map pins, project defaults, document numbering. Once HCM is
switched off, all of that has to live in SCM as **masters** that SCM owns and admins edit.

> **How sure this is.** The live HCM host (`HCM_BASE_URL`) can't be reached from where
> this was written, and no sample payloads are on disk (`docs/hcm-samples/` is gone).
> So the field list below comes from three places: `platform/hcm/mappers.py` (the only
> file allowed to name HCM fields), the test fixtures that copy live rows
> (`hcm/tests/test_mappers.py`, `integrations/webhooks.py` samples), and every place in
> the code that reads `raw`. **Phase 0 checks it against the real API before anything
> is built.**

---

## Part 1: How HCM sends data today

### 1.1 The big picture

SCM never talks to HCM while a user is working. A **sync** job (every few minutes,
plus "Sync now" on Settings > HCM & Config) calls HCM's REST API with an `X-API-Key`
header, walks every page, and copies each record into a local **mirror table**
(`hcm_*`). Every screen reads the mirror, never HCM.

```
HCM API ──(X-API-Key, paged JSON)──► client.py ──► mappers.py ──► hcm_* tables ──► whole app
                                       (retries,     (HCM field      (read-only,
                                        repeat walks  names → SCM     + full JSON
                                        until whole)  columns)        kept in `raw`)
                                                                         │
                                         after every sync ◄──────────────┘
                                         • rbac roles rebuilt from HCM roles
                                         • logins issued to new joiners
                                         • stocking points (LIP/MDP/WH) rebuilt
                                         • org directory pulled
```

Each table keeps two things:
- **Columns**: the fields SCM uses, picked out by `mappers.py`.
- **`raw`**: the whole record as JSON, with bank, salary, PAN, Aadhaar, DOB, gender
  and photo removed first (`scrub_raw`). Several features read fields that only exist
  in `raw` (SAC, GPS, village, mandal, office level). **Those need columns in the new
  masters, or they're lost.**

### 1.2 The endpoints, in the order they sync

| # | HCM endpoint | Mirror table | Synced today? | Rough size |
|---|---|---|---|---|
| 1 | `/offices/` | `hcm_offices` | yes | ~1,500 |
| 2 | `/departments/` | `hcm_departments` | yes | |
| 3 | `/sections/` | `hcm_sections` | yes | ~2,545 distinct |
| 4 | `/roles/` | `hcm_roles` | yes | 7 live ranks + catalogue |
| 5 | `/position-levels/` | `hcm_position_levels` | yes | small |
| 6 | `/projects/` | `mst_projects` (SCM-owned already) | yes | small |
| 7 | `/positions/` | `hcm_positions` + derived `hcm_position_assignments` | yes | ~4,000 |
| 8 | `/employees/` | `hcm_employees` (+ rescued posts) | yes | ~1,930 |
| – | `/facility-masters/`, `/facilities/` | `hcm_facility_types`, `hcm_facilities` | no (feeds are empty) | 0 |
| – | `/position-assignments/` | — | **deliberately not** (its ids clash with positions) | — |

### 1.3 Every node, what it means, and where SCM uses it

Key: ✅ = the new app will send it. ❌ = it won't, so a master has to hold it.
🔒 = removed on arrival, never stored.

#### A. Employee (`/employees/`)

HCM sends two shapes, and both are read: the **flat** current one and the older
**nested** one (`employee{}`, `position{}`, `project{}`, `office{}`).

| Node (flat / nested) | Stored as | Used for | New app? |
|---|---|---|---|
| `id` / `employee.id` | `hcm_employees.id` | **Identity.** The login token carries it; credentials (`sys_local_credentials`), every "raised by", approver and audit row point at it. ~85 reads. | ✅ |
| `name` / `employee.name` | `full_name` | Names on every document, approval and list (38 reads). | ✅ |
| `employee_code` | `emp_code` (unique) | Shown beside names, search, login lookup (23 reads). | ❌ |
| `status` | `is_active` | Who can sign in, who appears in pickers, who an approval can go to (37 reads). | ❌ *(ask for it)* |
| `email` (detail only) | `email` | Password-reset links and mail. HCM rarely sends it, so people type it on Profile. | ❌ |
| `phone` | `mobile` | Profile, contact on transfers and handover. | ❌ |
| `positions_details[]` / `position{}` | — | The posts the person holds (see Position below). | ❌ |
| `primary_position` | picks one entry above | Which post defines the person. | ❌ |
| ↳ `department_id`, `department_name` | `department_id`, `department_name` | Indent / procurement department, profile (9 reads). | ❌ |
| ↳ `section_id` | `section_id` | Profile ("Section: L I P"). | ❌ |
| ↳ `office_id`, `office_name` | `office_id`, `office_name` | Own office SAC on `/me`, transfer destination, scope OFFICE. | ✅ |
| ↳ `project_id`, `project_name` / `project{}` | `project_id`, `project_name` | **Default project for stock and indents**, PROJECT scope, job profiles (22 reads). | ❌ |
| `location_details{office_name,…}` | fallback for office name | Display only. | (covered by office) |
| nested `position.reporting_to[]` | parent of a rescued post | Reporting line for posts the positions feed misses (warehouse / SCM staff). | ✅ as **reports-to** |
| nested `position.role_name/role_id` | role on a rescued post | Rank. | ✅ as **designation** |
| nested `office.geo_location{state,district}` | `raw` | Not read by code. | – |
| 🔒 `pan_number`, `aadhaar_number`, `dob`, `gender`, `photo`, `bank_details` | dropped | Never stored (rule 10). | – |

#### B. Position, i.e. a post or seat (`/positions/`): **the backbone of SCM**

A position is a **chair**, not a person. "District Manager – Kurnool" is a chair; whoever
sits in it changes. SCM hangs almost every rule on the chair.

| Node | Stored as | Used for | New app? |
|---|---|---|---|
| `id` | `hcm_positions.id` | Session's "active position", ladder chains frozen in `wf_instances.resolved_chain`, stocking point links (`inv_position_locations`), floor access, job profiles (94 reads). | ❌ |
| `name`, `code` | `name`, `code` | Shown everywhere a post is chosen or printed. | ❌ |
| `role` / `role_id`, `role_name` | `role_id`, `role_name` | **The rank.** Approval ladder rungs are ranks (rule 8); STR sources are "same rank, same tier"; `rbac_roles` mirrors them; job profiles group by them (75 reads). | ✅ *(as designation, on the person)* |
| `reporting_to[0]` | `parent_position_id` | **The reporting tree.** Ladder climbs it at submit; SUBTREE scope; STO sibling rule (`parent_points`); escalation (14 reads). | ✅ *(as reports-to, person→person)* |
| `office` / `office_id` | `office_id` | Which stocking point the post is linked to; scope OFFICE. | ✅ *(on the person)* |
| `section` / `section_id`, `section_name` | `section_id`, `section_name` | **Makes a post a stocking point**: section "L I P" → LIP, "M.D.P" → MDP; section names like "WAREHOUSE-01" become **floors** of a warehouse (`rebuild_stocking_points`, `_rebuild_floors`). | ❌ |
| `department` / `department_id` | `department_id` | Document numbering scope, procurement, ladder config, profile. | ❌ |
| `project` / `project_id`, `project_name` | `project_id`, `project_name` | Project on each stocking-point link; ladders are per project. | ❌ |
| `job` / `job_id`, `job_name` | `job_name` | Display fallback when there's no role name (10 reads). | ❌ |
| `level_id` / `office_level_id` | `level_id` | Level name on profile. | ❌ |
| `office_level` (raw only) | `raw` | **Job-profile scope rung**: FACILITATE → BRANCH → DISTRICT/REGIONAL → HEAD (`rbac/profiles.py`, `ScopeRung`). | ❌ |
| `position_code`, `role_code` (raw only) | `raw` | Matched in `indents/service.py` (~line 745) to recognise warehouse / inventory roles. | ❌ |
| `assigned_employee{id,name}` | derived `hcm_position_assignments` | **Who sits in the chair.** All "my positions", the login position picker, approver lookup (75 reads on assignments). | ✅ *(implied: the person + their designation)* |
| `status` | `is_active` | A retired post drops out of ladders and pickers. | ❌ |

#### C. Office (`/offices/`)

| Node | Stored as | Used for | New app? |
|---|---|---|---|
| `id` | `hcm_offices.id` | Stocking point codes are built from it (`LIP-<office_id>`, `MDP-…`, `WH-…`), so `whs_warehouses` hangs on it. | ✅ |
| `name` | `name` | Warehouse names ("<office> - LIP"), everywhere. | ✅ |
| `code` | `code` | Profile. | ❌ |
| `level_name` | `office_type` | HEAD OFFICE / DISTRICT OFFICE / BRANCH OFFICE / FACILITATE: profile and `/me`. | ❌ |
| `office_type` | `office_mode` | **Mobile** (MMU vehicle) or **Warehouse**. A Warehouse office becomes a MAIN warehouse. | ❌ |
| `address` | `address` | Copied to the warehouse; "From" on gate pass and Delivery Challan. | ❌ |
| `district_name` | `city` | Address fallback, map district check. | ❌ |
| `state_name` | `state` | Address fallback. | ❌ |
| `sac` (raw) | `raw` | **Service Area Code** printed on indents, issues, consignments, transfer cards, `/me` (`mappers.office_sac`). | ❌ |
| `latitude`, `longitude` (raw) | `raw` | Trip planner map pins (`apply_hcm_coordinates`). | ❌ |
| `location` (village), `mandal_name` (raw) | `raw` | Map matching; address when the office has none. | ❌ |
| `status` | `is_active` | | ❌ |

#### D. Department (`/departments/`)
`id`, `code`, `name`, `office` (→ `office_id`), `head_employee_id` (never filled), `status`.
**Used for:** department name on indents, procurement, document-number scope
(`doc_numbering/scope.py`), ladder config pickers, masters lookup list. **New app: ❌**

#### E. Section (`/sections/`)
`id`, `code`, `name`, `department` (→ `department_id`), `status`.
**Used for:** the profile shows the name; the section **name on the position** decides
LIP/MDP tier and warehouse floors. The tier is worked out today by **reading letters
out of the name** ("L I P" → `LIP`), which breaks if someone renames a section.
**New app: ❌**

#### F. Role (`/roles/`)
`id`, `code`, `name`, `description`, `role_type`/`role_type_id`, `role_type_name`,
`job_family_id`, `job_family_name`, `project`/`project_id`, `project_name`, `status`.
**Used for:** `sync_hcm_roles` makes an `rbac_roles` row for each, so permissions and
job profiles can target them; ladder rung choices; monthly indent; flow config.
**New app: partly.** Designation arrives per person, but the catalogue (type, family,
project, ranks nobody holds yet) doesn't.

#### G. Position level (`/position-levels/`)
`id`, `level_code`, `name`, `rank`. **Used for:** level name on the profile. **New app: ❌**

#### H. Project (`/projects/`)
`id`, `code`/`project_code`, `name`/`project_name`, `start_date`, `end_date`, `status`,
`assigned_offices_details[]{id,name}` (only the first is kept).
Already SCM-owned (`mst_projects`); HCM only refreshes id, code, name, office.
**Used for:** projects own stock; ladders, job profiles, doc numbering and indents are
all per project. **New app: ❌**

#### I. Facility type / Facility (`/facility-masters/`, `/facilities/`)
Type: `id`, `code`, `name`, `status`. Facility: `id`, `code`, `name`, `facility_master`,
`office`, `address`, `status`.
**Used for:** `whs_warehouses.facility_id` (office fallback in `inventory/service.py`),
groups, a masters list. The feeds are empty and not synced. **New app: ❌**

### 1.4 What the new app covers, in one picture

```
                    TODAY (HCM)                         NEW APP
Employee   id name code status email phone          id name  ✅  (rest ❌)
           project department section
Position   id name code role parent office          — nothing directly —
           section dept project job level             (designation + reports-to + office
           office_level position_code holder           arrive on the PERSON instead)
Office     id name code level mode address          id name  ✅  (rest ❌)
           district state SAC GPS village mandal
Dept / Section / Level / Project / Facility         ❌ nothing
Role       full catalogue                           designation name/id per person only
```

**The main gap:** SCM is built on **chairs** (positions) with a **chair-to-chair**
reporting tree. The new app describes **people** with a **person-to-person** tree. So
the plan has to rebuild chairs from people, and keep the chairs SCM already has, so
ladders, stocking points and history keep working.

---

## Part 2: The design

### 2.1 Three rules for the design

1. **Every column has one owner.** Six fields are owned by the **feed** (the new app):
   they're read-only on screen and the feed overwrites them. Everything else is owned
   by an **SCM master**: admins edit it and no feed touches it. Rows never have mixed
   ownership, so nobody has to guess which source wins.
2. **The 40+ files that read `hcm_*` don't change on day one.** A new **composer** step
   builds the same `hcm_*` tables from *feed + masters*, instead of from the HCM API.
   Every ladder, stocking-point rebuild, scope check and print page keeps working
   unchanged. The `raw` keys that code reads today (`sac`, `latitude`, `mandal_name`,
   `office_level`, `position_code`…) are written back into a small synthetic `raw` so
   even those readers don't notice.
3. **The masters are seeded from today's mirror, once.** Nobody types 4,000 posts or
   1,500 office addresses. A script copies what HCM gave us (columns **and** the
   useful bits of `raw`) into the masters before HCM is switched off.

```
                 ┌──────────── NEW APP feed ────────────┐
                 │ emp id, name, designation,            │
                 │ reports-to, office id, office name    │
                 └───────────────┬───────────────────────┘
                                 ▼
   SCM MASTERS (admin-edited) ─► COMPOSER ─► hcm_* tables (same shape as today)
   offices, depts, sections,     (one place)        │
   roles, levels, posts,                            ▼
   employee profiles, projects,     unchanged: ladders, stocking points, SAC,
   facilities                       scope, rbac roles, logins, map, numbering
```

### 2.2 Where the code goes

- Tables: `mst_hr_*` (shared masters prefix). **Not** `mst_org_*`, because
  `mst_organizations` / `mst_org_departments` already exist for the org-directory feed,
  and the two are different things.
- Models in `shared/models/hr.py`; each master registered as a `MasterDef` in
  `shared/masters/defs.py`. That gives list/create/edit, **Excel template, export and
  all-or-nothing import for free** (`shared/masters/bulk.py`), plus `/usage` counts
  before a row is deactivated.
- Feed client + mapper + composer in `platform/hcm/` (lead-owned). The new app's field
  names live **only** in a new `mappers_people.py`, the same rule as today.
- Screens: **Settings › People & Org Masters**, one tab per master, through the shared
  kit. Feed-owned columns render read-only with a "from People app" tag.
- Switch: `ORG_SOURCE=HCM | PEOPLE_APP` in `.env` (rule 13), so we can run both,
  compare, and roll back by changing one line.

---

## Part 3: The masters, one by one

For each master: **what it holds**, **who owns each field**, **what it feeds**, and
**how it's filled**.

### Master 1: Offices (`mst_hr_offices`)

| Column | Owner | Feeds |
|---|---|---|
| `id` (= new app's office id), `name` | **Feed** | warehouse names/codes |
| `code` | SCM | profile |
| `office_level` (HEAD / DISTRICT / REGIONAL / BRANCH / FACILITATE): a dropdown off Master 5b | SCM | `/me`, profile, **job-profile scope rung** |
| `office_kind` (FIXED / MOBILE / WAREHOUSE) | SCM | **WAREHOUSE ⇒ MAIN warehouse** in stocking points |
| `address`, `village`, `mandal`, `district`, `state`, `pincode` | SCM | warehouse address, gate pass "From", Delivery Challan, map matching |
| `sac` | SCM | SAC on indents, issues, consignments, `/me` |
| `latitude`, `longitude` | SCM | trip-planner pins (still below a MANUAL pin) |
| `is_active` | SCM (+ feed: gone from feed ⇒ flagged) | pickers |
| `needs_review` | system | "new office from the People app, fill in level/kind/address" |

- **Seeded** from `hcm_offices` columns + `raw` (`sac`, `latitude`, `longitude`,
  `location`, `mandal_name`, `district_name`, `state_name`).
- **On each feed:** a new office id is created with `needs_review = true`; a rename
  updates `name` only. Nothing else is touched.
- **Validation:** SAC format, lat/long inside AP (same check `hcm_point` uses), one
  office per id.

### Master 2: Departments (`mst_hr_departments`)
`id`, `code`, `name`, `office_id` (optional), `is_active`. **All SCM-owned.**
Feeds: indent/procurement department name, doc-number scope, ladder config picker.
Seeded from `hcm_departments`. New departments get **new SCM ids from a high range
(e.g. 9,000,000+)** so they can never clash with an HCM id already stored on documents.

### Master 3: Sections (`mst_hr_sections`)
`id`, `code`, `name`, `department_id`, **`stocking_tier`** (NONE / LIP / MDP),
**`is_floor`**, `is_active`. **All SCM-owned.**

This master **replaces guessing from the name**. Today "L I P" becomes LIP by reading
letters out of the section name (`SECTION_TIER`, `_letters`), and floors are guessed
from words like "WAREHOUSE". With explicit flags, renaming a section can't quietly turn
off 948 stocking points.
- **Seeded:** the tier and floor flags are filled using **today's guessing rules, run
  once**, so the result is identical on day one. The composer then reads the flag
  and stops guessing.

### Master 4: Designations / Ranks (`mst_hr_roles`)
`id`, `code`, `name`, `description`, `role_type`, `job_family`, `project_id`,
**`feed_key`** (what the new app calls it), `is_active`.
- **Feed:** designation arrives per person. If the new app sends a stable **id**,
  `feed_key` is that id. If it sends only a **name**, `feed_key` is the name, and an
  unknown name lands in a "map this designation" queue instead of creating a new rank.
  Every ladder rung is a rank, so a typo must never quietly create a rank nobody climbs to.
- **Feeds:** ladder rungs, `rbac_roles` (`sync_hcm_roles` keeps working, now off the
  composed table), same-rank STR sources, job profiles, monthly indent.
- **Seeded** from `hcm_roles`. **Keep the existing role ids**, because ladders store them.

### Master 5: Levels
- **5a. Position levels** (`mst_hr_position_levels`): `id`, `code`, `name`, `rank`.
  Seeded from `hcm_position_levels`. Feeds the profile level name.
- **5b. Office levels** (`mst_hr_office_levels`): `code`, `name`, `rank`. This is the
  FACILITATE → BRANCH → DISTRICT/REGIONAL → HEAD ladder that `ScopeRung` reads. Today
  it hides in `hcm_positions.raw["office_level"]`; it becomes a real list that
  Master 1 points at.

### Master 6: Posts / Positions (`mst_hr_positions`): the most important one

| Column | Owner | Feeds |
|---|---|---|
| `id`, `code`, `name` | SCM | everything that names a post |
| `role_id` | SCM, **kept in step with the holder's designation** | ladders, rank rules |
| `office_id` | SCM, **kept in step with the holder's office** | stocking-point link |
| `parent_position_id` | **derived from reports-to** (see below) | ladder climb, SUBTREE, STO siblings |
| `department_id`, `section_id`, `project_id`, `level_id`, `job_name` | SCM | LIP/MDP tier, floors, project links, numbering |
| `legacy_position_code`, `legacy_role_code` | SCM (seeded from raw) | `indents/service.py` role match |
| `is_active` | SCM | |

**How a person finds their chair on each feed run:**

1. **Already seated?** If the person is in a chair (assignment exists) and their
   designation + office still match it, nothing changes.
2. **Moved?** If their office or designation changed, look for a **vacant chair** with
   the new office + designation, and seat them there. A post they leave becomes vacant;
   it isn't deleted.
3. **Nothing fits?** Create a chair automatically (`AUTO-<emp id>`), copying office and
   designation, with `needs_review = true` and department/section/project empty. It
   appears in the **"Needs details" queue** (Part 4). Until an admin sets a section,
   it doesn't become a stocking point, which is the same as today for a post with no
   section.

**How the reporting tree is rebuilt:**
- `parent_position_id` of a **filled** chair = the **primary chair of the person it
  reports to**.
- A **vacant** chair keeps the parent an admin set. A ladder can still climb past an
  empty seat, as it does today.
- If reports-to points at someone with no chair, or creates a loop, the old parent is
  kept and the row is flagged. **A bad feed record never breaks the ladder.**

- **Seeded** from `hcm_positions` (~4,000 rows, ids kept), including the posts rescued
  from employee records (warehouse / SCM staff).

### Master 7: Seats / Assignments (`mst_hr_assignments`)
`employee_id`, `position_id`, `is_primary`, `valid_from`, `valid_to`, `source`
(FEED / MANUAL), `is_active`.
- The **primary** seat is FEED-owned (worked out as in Master 6).
- **Extra seats are MANUAL.** HCM let one person hold two posts (a Driver who is also
  the LIP Store Keeper). The new app sends one designation, so extra posts are added on
  this screen and **the feed never removes them**.
- Feeds: login position picker, "my positions", approver lookup, stocking-point access.

### Master 8: Employee profile (`mst_hr_employee_profiles`)
Keyed on `employee_id`. **Name stays feed-owned on the employee itself.**

| Column | Owner | Feeds |
|---|---|---|
| `emp_code` (unique) | SCM *(or feed, if the new app adds it)* | shown beside names, search |
| `email`, `mobile` | SCM (and the person on Profile, as today) | password reset, contacts |
| `default_project_id` | SCM | **stock/indent default project**, PROJECT scope |
| `department_id`, `section_id` | SCM, defaults from the primary chair | indent department, profile |
| `status_override` | SCM | lock someone out even while the feed lists them |
| `left_on` | system | set when the feed stops sending them |

- **Seeded** from `hcm_employees`.
- **A new joiner** gets a profile with project/department **taken from their chair**,
  and a login exactly as today (`_issue_missing_logins`).

### Master 9: Projects (`mst_projects`, already exists) + `mst_hr_project_offices`
- Becomes **fully SCM-owned**: the `read_only` flag on its MasterDef is removed and write
  routes are added. Add `start_date`/`end_date` to the screen and a **project ↔ offices**
  child table (HCM's `assigned_offices_details`, of which only the first is kept today).
- Nothing in the new app touches it.
- **This also fixes a known problem:** CLAUDE.md records that a project re-keyed by HCM
  couldn't be put right by hand, because the master was read-only.

### Master 10: Facility types & Facilities (`mst_hr_facility_types`, `mst_hr_facilities`)
Same columns as today. **Low priority:** the HCM feeds are empty. Phase 0 counts the
rows and how many `whs_warehouses.facility_id` are filled. If it's zero, keep the
tables read-only and hide the tab; don't build a screen nobody needs.

### What is not built
- **Bank, salary, EPFO, health, PAN, Aadhaar, DOB, gender, photo**: never stored, as
  today.
- **HCM's own position-assignments feed**: not used today (its ids clash).
- **`head_employee_id`** on departments: HCM never filled it.

---

## Part 4: The "Needs details" queue

When the feed brings something SCM can't fully place, it gets a row here instead of
being dropped:

| Trigger | What an admin does |
|---|---|
| New office id | set level, kind, address, SAC, GPS |
| New designation name not mapped | map it to an existing rank, or add a rank |
| Auto-created chair | set department, section (⇒ LIP/MDP), project |
| Reports-to unknown / loop | fix it in the new app, or set the parent by hand |
| Employee missing from feed | confirm they've left (deactivate), or keep them |

A Home card shows the count, so nothing sits there unseen.

---

## Part 5: Delivery phases

| Phase | What | Done when |
|---|---|---|
| **0. Facts** | Script `scripts.hcm_payload_inventory`: one scrubbed sample + every key seen, per endpoint, + row counts (incl. `facility_id` usage). **Get the new app's contract in writing** (see the questions below). | Field list in Part 1 confirmed or corrected |
| **1. Tables** | Models + one Alembic migration (merge-safe, single head) + `bootstrap` creates them | `alembic heads` = 1, bootstrap green |
| **2. Seed** | `scripts.seed_hr_masters` (preview by default, `--apply`, idempotent): copy mirror + raw into masters; compute section tier/floor flags with today's rules | Row counts match the mirror; tier flags give the same 948 LIP / 33 MDP / 2 MAIN |
| **3. Screens** | Settings › People & Org Masters (9 tabs) + Needs-details queue; permission codes added in `rbac/permissions.py` | Admin can edit; feed columns read-only |
| **4. Feed** | New-app client + `mappers_people.py` + webhook handler option | Pulls and stores the six fields |
| **5. Composer** | Builds `hcm_*` from feed + masters; `ORG_SOURCE` switch; post-sync hooks unchanged | With `ORG_SOURCE=HCM` nothing changes |
| **6. Side-by-side** | Dry-run composer from the new app, **diff against the HCM mirror**: every employee's chair, every ladder chain for a sample of documents, stocking points, SACs | Differences listed and explained |
| **7. Cutover** | Flip `ORG_SOURCE=PEOPLE_APP`; HCM sync off | Ladders resolve, logins work, stocking points unchanged |
| **8. Clean-up (later)** | Move consumers from `hcm_*`/`raw` reads to the masters directly; replace the copy-pasted address-from-raw code in `warehouse/service.py` and `logistics/transport.py` with one helper | No code reads `raw` |

**Tests:** seed counts and idempotency; tier flags = old letter rules; chair-matching
(stay / move / auto-create); reports-to → parent (including loops and unknown boss);
MANUAL seats survive the feed; designation typo goes to the queue; composer output equals
today's mirror on a seeded fixture; ladder resolution unchanged; `/me` SAC unchanged.

---

## Part 6: Questions for the new app's owners before building

These decide the design, so they come first.

1. **Are employee ids the same as HCM's?** Logins, every document and every approval
   point at them. If not, a one-time id map and a cutover script are needed, like
   `hcm_cutover.py`, and passwords must be re-checked person by person.
2. **Are office ids the same as HCM's?** Warehouse codes are `LIP-<office id>`. New ids
   would make every stocking point look new, and stock sits on the old ones.
3. **Is designation sent as an id or only a name?** An id is much safer for ladders.
4. **Is reports-to an employee id?** (Not a name, and not a position.)
5. **Is there an active/left status?** If not, "missing from the feed" is the only
   signal, and it should only count when the feed comes back complete (the same rule
   `fetch_all_checked` uses today).
6. **Push (webhook) or pull (API)?** Both fit. The webhook path already exists in
   `integrations/webhooks.py`.
7. **Can they add employee code, email and mobile?** Each one they send is one less
   column for SCM admins to maintain.
