# Architecture

Baseline: 2026-11-12, adapted from the OpenBGA Environmental LIMS architecture of 2026-11-08. Product policy:
`docs/product.md`; installed versions: manifests/lockfiles. Working assumption: one repository
organization per deployment, staff-only access, modest volume and online operation. No shared
tenancy or offline sync.

## Stack

Use a Django monolith with server-rendered pages and PostgreSQL. Python is a good fit for exact
decimal data handling and integrations with scanners and printers; Django supplies mature forms,
authentication, transactions, migrations and an ORM in one conventional application.

| Area | Selected baseline | Reason |
| --- | --- | --- |
| Runtime/framework | Python 3.14.10; Django 5.2.19 LTS | Supported combination; Django security support through April 2028 |
| Database | PostgreSQL 17; Psycopg 3.3.9 | Exact numerics, constraints, row locks and managed backups |
| Identity | Django sessions/auth/groups + django-allauth 65.22.0 | Standard account lifecycle, rate limits and MFA capability |
| UI | Django templates/forms, Bootstrap 5.3.8, HTMX 2.0.11, DataTables 3.1.5 | Mature components and progressive enhancement without a separate SPA |
| Serving | Gunicorn 26.2.0, WhiteNoise 6.12.0 | One web service; locally served versioned static assets |
| Documents | WeasyPrint 70.0; python-barcode 0.16.1 | Label and manifest PDFs; standard Code 128 SVG generation |
| Tooling | uv lockfile; Ruff; pytest-django; Playwright | Reproducible environment and focused server/browser verification |

Versions are those OpenBGA Environmental LIMS checked against publisher documentation and package registries
on 2026-11-08, except django-allauth and Psycopg, whose newer patch releases the fresh OpenBGA Biorepository
`uv.lock` of 2026-11-12 resolved (allauth 65.22.0 adds reauthentication-by-code pages, which have
help). `uv.lock` pins the resolved transitive dependencies and CI builds and checks the container. Use current compatible security patches.
PostgreSQL's managed minor patch is provider-controlled. SciPy is not carried over: no OpenBGA Biorepository
feature needs statistics. See [Django support](https://www.djangoproject.com/download/),
[Python compatibility](https://docs.djangoproject.com/en/5.2/faq/install/),
[allauth requirements](https://docs.allauth.org/en/latest/installation/requirements.html),
[Bootstrap](https://getbootstrap.com/docs/5.3/getting-started/introduction/),
[HTMX](https://htmx.org/docs/) and [WeasyPrint dependencies](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html).

A React/API split adds contracts and deployment/testing surface without a demonstrated need.
Use DataTables with its Bootstrap adapter and ColReorder for column presentation only. Keep
Django-rendered rows, full-queryset filtering/sort links and pagination; disable client sorting,
search and paging. Per-user preferences on the server (`core/preferences.py`) store column
IDs/order/visibility, page size and sort only, with keyboard controls and reset. No Ajax row API
or second table/query framework.

## Shared platform

OpenBGA Biorepository is the sibling of OpenBGA Environmental LIMS and deliberately shares its platform layer:
`config/`, `accounts/`, `core/`, root `templates/` and `static/`, the `e2e/` harness, platform
tests, the agent skills and rules in `.agents/`, `docs/ui-standards.md`, CI and deployment files. Keep those files as
close to the Environmental LIMS originals as the rename allows, so fixes can move between the two products
as patches. The bootstrap of 2026-11-12 is the baseline for that comparison.

Naming (2026-11-16): the product is OpenBGA Biorepository, in `openbga/biorepository` (formerly
Vapor Phase, `openbga/vapor-phase`); its sibling is OpenBGA Environmental LIMS,
`openbga/environmental-lims` (formerly Smart Roots LIMS). The older names survive only as legacy
identifiers, for example the Render service, database and cron names, the demo hostname, the `vapor`
database and user (and the `vapor_*` CI and test databases), the `vapor.*` logger, the `vr-` prefix,
the `VP-` identifier examples and the Docker Compose project name `vapor-phase`. GitHub redirects the old repository URL, but not the GitHub Pages
site, which moved from `openbga.github.io/vapor-phase/` to `openbga.github.io/biorepository/`.

Names fixed before the first migration and deployment:

| Thing | Value |
|---|---|
| Distribution and image name | `biorepository` |
| Render service | `vapor-phase`, kept from before the 2026-11-16 rename so existing Blueprint instances and the public demonstration at `vapor-phase.onrender.com` stay the same resources |
| Database name and user (development) | `vapor` (compose: 127.0.0.1:55434) |
| Render database | `vapor-phase-db`, database and user `vapor` |
| Organization singleton (Environmental LIMS `Lab`) | `core.Repository`, exposed to templates as `repository` |
| Setup command (Environmental LIMS `setup_lab`) | `setup_repository` |
| URL prefix for organization pages (Environmental LIMS `lab/`) | `repository/` (URL names unchanged) |
| Roles (groups) | `admin`, `manager` (repository manager), `technician`, `viewer` (default list) |
| Disposal approval (Environmental LIMS `authorize_release`) | permission `accounts.approve_disposal`, granted per person |
| Request logger (Environmental LIMS `roots.request`) | `vapor.request` |
| CSS/JS prefix | `vr-` kept, so platform files stay comparable with Environmental LIMS |
| Theme | Own visual direction (Cryo, 2026-11-18): own tokens, fonts (Geologica, Martian Mono), mark and shell; component markup and class names stay shared |
| Specimen ID | `VP-` and six or more digits from a PostgreSQL sequence |

Intentional divergences from Environmental LIMS (keep this list current):

- The staff workspace uses the available width between the shell gutters. Wide registers and
  the storage map can use the whole screen while dialogs and short forms keep their own widths.
- The storage map is a projection of existing active locations and positions. Layout edits use
  the same authorized forms and storage operations as the records. A slot count change takes the
  storage gate, rechecks the highest occupied slot and advances the topology revision. Drawing
  the map reads that revision on both sides of the location and grid queries to detect moves.
- `accounts.User` has no client link; there is no portal. Portal layout, portal navigation,
  client announcements (`show_to_clients`) and client checks in roles, setup and admin are gone.
- The immutability trigger function `prevent_record_mutation()` lives in `core` (migration 0002,
  which also protects `core_auditevent`); each app attaches it to its own event tables in its own
  migration with `core.immutability.protect_history`. Environmental LIMS attached a domain table in the
  core migration.
- One `staff_role_required` decorator, in `accounts.roles` (Environmental LIMS had one per domain app).
- No role group receives disposal approval; `setup_repository` creates the four role groups only.
  Environmental LIMS gave release authority to the `approver` group.
- The bench and manager dashboards and Repository status use the biorepository’s roles,
  domain queues and storage census. Counts reuse the filters in the corresponding registers.
  Repository status and the manager dashboard share the deadline and capacity calculations.
  The capacity table and path bar use the same census snapshot on each visit.
  Repository indicators (`core/indicators.py`) registers each indicator section with its app
  and a loader in that app's `indicators` module, like the dashboards' queue sections; the
  drill-down links name the registers' date filters in one place per app. Period bounds are
  UTC instants; only link dates are read in `TIME_ZONE`. The current month's links add the
  register's hidden "up to" instant filter. Specimen flow applies the recording cutoff to
  every span because a backdated event can change an earlier count. The cutoff uses an explicit
  UTC offset so it identifies the same instant during a repeated local hour.
  A section is one of two table shapes (`duration_table`, `figures_table`), or several
  `figures_table`s under one definition (specimen flow). Specimen flow counts custody events in
  PostgreSQL (grouped by local month and by total) through `specimens.queries.flow_events`, the
  Specimens register's event filter. The demonstration seeds
  record earlier history under `core.demo_clock.recorded_at`.
- Navigation (`core/templatetags/navigation.py`) and form surfaces (`core/form_surfaces.py`) hold
  OpenBGA Biorepository routes only.
- The shared remote select in `core/lookups.py` registers biorepository choices for coded
  participants, storage locations and inventory audits. The Free positions lookups accept the
  full length of a four-level rack path. In `static/js/controls.js`, a typed remote search
  shows the records returned for that query while preserving the submitted selection.
- `core/security_headers.py` has no PDF-preview framing exception (Environmental LIMS reporting).
- The `action_label` history filter is `core/templatetags/history.py` (Environmental LIMS
  `laboratory_extras`).
- Error pages choose the shell by `user.is_authenticated` (Environmental LIMS also chose the portal).
- Shell (2026-11-18): a light top bar with section menus (`includes/nav_staff.html` renders the
  navigation groups as disclosure menus) and a storage path bar (`includes/storage_path.html`)
  replace Environmental LIMS's sidebar. The `<nav>` keeps the `vr-sidenav` and `vr-navlink` classes,
  which tests address. The specimen and location lookup wraps with the tools. The storage path
  and scroll padding use the same measured top bar height as page help, with the standard height
  as a fallback. There is no collapsed-navigation preference and no `static/js/sidebar.js`.
- Chart.js is not vendored, and `core/widgets.py` (the list-or-other and
  suggestion inputs) with its widget templates is not carried over: no OpenBGA Biorepository page uses them.
  `static/css/app.css` drops their styles and the Environmental LIMS domain styles (quote documents,
  requested-test pickers, container rows, the labels menu).
- Uploaded files are `core.Attachment` rows (`core/attachments.py`, migration `core` 0003): each
  file stored once and referenced by equipment and distribution event versions, with the optional
  `ATTACHMENT_STORAGE_LIMIT_BYTES` total cap. Environmental LIMS keeps attachment bytes on its
  `laboratory` records.
- The file control in `static/js/controls.js` honours `data-vr-max-total` on its input: it states
  beside the field when the selected files together exceed that many bytes and stops the
  submission, because `RequestBodyLimitMiddleware` refuses such a request before the form can
  name the field. The incoming shipment form, which takes several files, sets it.
- `static/js/form-dialog.js` refreshes shared row-selection counts after restoring controls from
  their temporary loading state; `static/js/app.js` exposes the existing initializer for that call.
  The form dialog also closes the Bootstrap dropdown that launched it so its toggle can regain
  focus when staff dismiss the dialog. Split specimens opts into opening a GET selection
  directly in the dialog with `data-vr-form-selection` to preserve the register and checked rows.
- Entry grids (2026-12-14): in `static/css/app.css`, Tom Select's clipped original select in a
  table has no minimum width, and a field's errors in a table cell wrap, so a refused row's
  error stays in view at 390 px. `config/settings.py` sets `DATA_UPLOAD_MAX_NUMBER_FIELDS` to
  2000 so a batch form of 200 rows (`specimens.services.MAX_BATCH`) can be posted.
- More filters (2026-12-31): `static/css/app.css` sets Tom Select's minimum end padding
  for single selections with a clear button. This keeps long choices such as No visit
  information readable when the button appears.
- List toolbar (2027-01-02). In `static/css/app.css`, inline checkboxes use the shared control
  height. Checkboxes and buttons reserve a label line only on wider screens with labelled fields.
- Component registry (`core/templatetags/ui.py`, 2026-11-18): no `matrix_tag` (domain);
  `grid_toolbar` derives its errors and chips so it also runs on pages without a filter form;
  `history_panel` loads `history` instead of `laboratory_extras`; component wording says
  "repository" (required-fields note, date-field zone label). Filter chips keep the remove link
  visible when long values such as logger filenames exceed the available width. `tests/test_include_isolation.py`
  covers every registered component, and `tests/test_ui_standards.py` also counts
  `{% post_button variant="primary" %}` as a primary action.
- `_event_extra.html` history extras emit block lines inside the item's `.vr-timeline-meta`.
- Account pages (2026-11-18): `locale/en/LC_MESSAGES/django.po` (compiled `.mo` committed, on
  `LOCALE_PATHS`) sentence-cases allauth's English strings, guarded by `tests/test_locale.py`;
  `templates/allauth/elements/{field,button,badge}.html` render Bootstrap fields, an outline-danger
  destructive button first and the primary last, and badges through `{% status %}`. The top-bar
  lookup is `includes/specimen_lookup.html` (Environmental LIMS `sample_lookup.html`). All portable
  to Environmental LIMS unchanged.
- Form dialog (2026-11-18): a form opened by its address opens over its Cancel page through the
  `#vr-form=` handoff (from OpenBGA QM LIMS); Environmental LIMS keeps such a form as its own page.
  `{% row_select %}` keeps the value of a disabled row; `{% history_panel collapsible=True %}` opens
  up to five events and collapses longer histories. Preferences have no `nav.collapsed` or
  `whats_new` keys (no sidebar; What's new keeps its browser mark).
- Cross-app presentation seams (2026-11-18), one registry per seam, filled in `AppConfig.ready`;
  neither side imports the other's models, views or forms: `storage.pathbar.EXCURSION_SOURCES`
  (equipment registers the units with an open excursion for the path bar census) and
  `specimens.record_links.DISTRIBUTION_SOURCES` (distribution registers
  `record_rows.specimen_rows(user, specimen)`, which returns nothing unless the user may read
  distribution), `specimens.arrivals.ARRIVALS` (distribution registers the open incoming
  shipments, the link written with a registration and the specimen record's shipment link), and
  `specimens.record_links.SECTION_SOURCES` and `QC_RESULT_SOURCES` (quality registers its quality
  control results section and batched latest-result reader). The box map's held wells come through the existing `{% attach_specimens %}` seam.
- `static/js/grid.js` uses the declared visibility of columns added after a layout was saved.
  The Specimens register can grow past 60 columns as fields are defined. Its layouts in
  `core/preferences.py` are bounded by the existing request size instead of the fixed column count.
- Saved searches belong to `specimens` because sharing needs an owner, access checks and an
  audit trail. Grid preferences stay personal. The shared menu has a scroll limit in
  `static/css/app.css` only when it contains saved searches.
- `core/grids.py` exposes the sorted queryset before pagination so the training register
  and its CSV share the same ordering, including ties. Storage, specimen imports, disposal requests, distribution, equipment and quality
  use the same grid helper to return staff to their filtered register when a CSV exceeds the row limit.
- `templates/includes/pagination.html` accepts a fixed page size without a rows-per-page control
  for the excursion hold picker and record timelines in storage, distribution and equipment. Its optional anchor returns staff
  to the selected timeline. The shared history panel accepts a footer for the record’s pager.
  The history item accepts an optional exact time label for the specimen timeline.
  Record retention uses the fixed-size pager for its statement changes and exposes the recorded
  before and after text in an expandable entry.
- The `checks` workflow's `application` job allows 60 minutes (Environmental LIMS: 30): the OpenBGA Biorepository
  suite is larger. Lower it if CI runs leave room.
- The `checks` workflow's `browser` job allows 45 minutes (Environmental LIMS: 20): it includes the
  form sweep over every dialog form and the per-role page sweeps. The job keeps its name, which the
  `main` ruleset requires.
- What's new (2026-11-17) shares `core/changelog.py`, the `changelog` management command, the
  `changelog` workflow and the entry format with Environmental LIMS. It differs in where an
  account's seen entries live: they do not use the server preferences (`core/preferences.py`);
  `static/js/whats-new.js` keeps them in the browser's local storage per account (as the help
  panel does) and computes the unread count from `indicator_data()` embedded in each page (a first visit in a
  browser therefore starts with nothing unread, per browser rather than per account);
  Environmental LIMS stores them in its per-user preference table and renders the count on the
  server. The page uses this product's card markup instead of the `{% panel %}` tag, and its
  "Go to" links are offered only to accounts that may open the page: the destination's menu item
  is visible to them and its own view admits their roles (`navigation.offered`, which reads the
  roles `staff_role_required` records on the view or a dashboard route's page roles).

## Application boundaries and integrity

Keep a few Django apps within one project and database. Views/forms handle transport and
validation; small explicit domain functions handle multi-record transitions in
`transaction.atomic`. Ordinary ORM queries need no repository wrapper. Use constraints and
selective row locks/version checks for concurrency. Do not encode approval policy in signals or
spread it across UI handlers.

### Domain applications

| App | Owns |
|---|---|
| `storage` | Sites, rooms, storage units and classes, container types and grids, racks, boxes, positions, occupancy, moves |
| `specimens` | Participants (coded), collections, specimen types, identifier kinds, specimens and aliquots and their other identifiers, quantity ledger, placement, custody events, check-out/in, holds, disposal |
| `equipment` | Equipment linked to storage units, service events, LN2 level and fill log, temperature readings and excursions |
| `quality` | Box inventory audits with immutable snapshots and observations; random location checks (a frozen random draw of stored specimens with their expected locations, and its final result); deviation reports, investigation, corrective action and independent review; staff training assignments and completion evidence with append-only history; the quality control test catalogue and quality control results on specimens with their versions |
| `distribution` | Studies and their collections, consent records and withdrawals, institutions, investigators, requests and decisions, allocations and pick lists, shipments and manifests, receipts, returns, agreements |

Specimen and location labels share the PDF renderer, stock and print audit in `specimens`. It reads storage codes. Only the Boxes and Racks and shelves registers offer 200 rows per page so a whole label batch can be selected. The shared page size options, validation and preferences use the same route check. Storage templates offer the label links only when `specimens` is installed, so `storage` has no dependency on it. Pick lists and manifests live in `distribution`. The `quality` app holds inventory audits, location checks, deviations, staff training records and quality control tests and results, and renders its own location check list PDF.

Integrity rules: append-only event tables protected by database triggers; one occupant per
position by a unique constraint, allocation under row lock; state change, checks and audit event
in one transaction; optimistic revision on edited records; exact numerics with units. `specimens`
depends on `storage`, never the reverse: storage exposes positions and containers, and learns what
occupies them only as opaque occupancy keys. `equipment` depends on `storage`, reads specimen
history through public queries, and places explicitly selected manual excursion holds through the
specimen service under the storage gate. Holds and their excursion provenance commit together;
equipment never changes specimen rows directly. `distribution` depends on `specimens` and `storage`
and changes specimens only through the specimens services (holds, check-out and check-in, dispatch, return).
Neither `storage` nor `specimens` depends on `equipment`, `distribution` or `quality`.
`quality` reads storage and specimen identities and takes the storage gate for consistent audit
snapshots and completion checks. It never changes custody or inventory. Its snapshots and
finalizations use the same append-only database protection as other history records.
A location check is drawn under the storage gate: the pool (specimens holding a position, with no
open check-out, not disposed of or distributed, in the chosen units and registration window) is
read, sampled with `random.SystemRandom` over its sorted ids, and each sampled specimen's path and
occupancy, position and box revisions are frozen in one append-only row with the scope, pool size,
pool digest and method. Tests inject a seeded generator; pages never do. Cancelling and completing
take the gate and then the check row. Completion rechecks each sampled specimen under the gate: its
storage key's position, its current path by identity, code and slot, and any movement of it
recorded (server time, since a move's occurrence time can be backdated) at or after the draw. Any
of these refuses completion and names the specimens. The storage key's revision is not compared,
because holds, disposal requests, custody transfers and record corrections raise it without
moving the specimen; every location change writes a move record. The results go into the check's
one append-only finalization row with their counts, in the transaction of the audit event.
Deviation transitions lock their own record and check its revision; they change no storage or
specimen state and need no storage gate. The report is undeletable, and every change adds a
protected event and field-level audit entry in the same transaction. Optional links to equipment
excursions, inventory audits and location checks provide context without changing their workflows.

Quality control tests and results belong to `quality` (decided 2026-12-14 with #135): they are
records about specimens that never change custody, inventory or eligibility, `specimens` never
depends on `quality`, and `distribution`'s allocation view (#136) reads them without importing
`quality`. A `QualityTest` is an undeletable catalogue entry with an optimistic revision and
audited changes; its code and result type are fixed once a result uses it. A `QualityResult` is
the undeletable stable identity of one measurement (the application never changes its specimen
or test) pointing at its current append-only `QualityResultVersion`. A version keeps the exact
decimal and the entered text (or the listed value) and copies the test's unit, so catalogue
corrections never change a recorded result (a correction may keep a listed value no longer
offered or a value with more decimal places than the test now declares); a correction or withdrawal locks the result, checks its revision and
appends a version with its reason in the transaction of the audit event. Results attach to the
measured specimen only, never to its aliquots or derivatives. Presentation reaches the specimen
record and other apps through `specimens.record_links`, filled in `QualityConfig.ready`:
`SECTION_SOURCES` (a section rendered from the owning app's partial) and `QC_RESULT_SOURCES`
(`latest_qc_results(user, specimen_ids)`, the latest effective result per test for many specimens
in a constant number of queries, empty for a user who may not read them).

Specimen fields (13.1) use the specimen catalogue and the storage gate. Field values have
their own append-only versions. Before disposal, editing these values alone leaves the specimen
and occupancy revisions unchanged to preserve any approval. Registration uses a small addition to
the shared app script to filter optional fields by specimen type. The server checks applicability
again on save.

Other identifiers on a specimen (a container barcode, a sender's identifier; #153) belong to
`specimens`. An `IdentifierKind` is a specimen catalogue entry whose code and `unique_values` are
fixed once an identifier uses it. A `SpecimenIdentifier` row keeps the value as printed (outer
whitespace trimmed, compared exactly) and a copy of the kind's `unique_values`; a trigger refuses
its deletion and every update except setting `ended` once to an append-only `IdentifierEnd` (actor,
time, reason). Partial unique indexes on current rows refuse a second current value of a unique
kind and a second current identifier of one kind on one specimen, so concurrent saves are decided
by the database. Adding and ending take the storage gate before the specimen lock so packed
revision checks and disposal decisions cannot race a change. Neither alters the occupancy. Adds also
take a shared lock on the kind before reading the current setting. An immediate composite
foreign key enforces agreement between the copy and the kind even for the first identifier
during a concurrent catalogue edit. The top-bar lookup tries the specimen ID first, then
current identifiers, then location codes. CSV reads each current code and value in the same
query that selects the specimens. Register filter chips keep literal text such as “True” and “all” distinct from
a checked box and a choice that clears a filter.

A split stores the collection and processing details on each child when it is created.
The derivation link is inserted in the same transaction. A PostgreSQL trigger on that link
rejects incomplete copies by older workers during deployment overlap or code rollback.
The check runs only on insertion so staff can later correct one record independently.
A CSV import uses the same derivation link for lineage it records from an earlier inventory.
The link to the immutable validation identifies an imported derivation. Only imported derivations
have zero consumption, so registration creates no parent debit. An older worker refuses previews
validated with the new schema version.

The Participant files register belongs to `distribution` so the same register can hold coded
participant imports and consent imports. Only `specimens` creates and owns participant records.
A validation retains normalized rows, the file digest and diagnostics. A single append-only
commit and its row links identify exactly which records were created or already present.
The storage gate serializes commit with catalogue edits and single entry. The specimen import
still requires an existing code and has no dependency on `distribution`.

An outgoing shipment keeps the agreement in force at dispatch. A request can be relinked for
later shipments. A PostgreSQL trigger preserves the original agreement and fills it on dispatch
by older workers during upgrades. The migration reconstructs earlier links from request and
dispatch events in recording order. Missing or ambiguous links stop the migration for review.

Study visits belong to distribution. It registers the choices for each currently governed
collection through `specimens.visits` and adds the foreign key for the opaque visit ID.
This keeps specimens usable without distribution. Visit edits and registration share the
storage gate so a collection cannot change studies between validation under lock and save.
The registration and correction forms filter visits by collection in the shared app script.

Incoming shipments belong to `distribution`, which owns the Institutions catalogue. A stable
`IncomingShipment` points to an append-only `IncomingReceipt` and owns the field-level audit
history. Each receipt has protected links to its evidence in `core.Attachment`. The shipment row
is undeletable but not frozen: its status changes, and a correction appends a receipt version and
points the shipment at it. Specimen links (`IncomingShipmentSpecimen`, append-only, one
shipment per specimen) live in `distribution` and refer to the stable shipment, the specimen and
any import batch. Registration and import commit reach them through `specimens.arrivals`, the
hook `distribution` registers in `AppConfig.ready`: the link runs inside the registration's
storage operation, after the storage gate, locks the shipment row, refuses one that is not open
and records its audit event, so the registration and its links commit together or not at all.
Verification (`IncomingVerification`, one per receipt version), discrepancies
(`IncomingDiscrepancy`) and their resolutions (`IncomingDiscrepancyResolution`) are append-only
rows on the shipment; a verification and a discrepancy also record the receipt version they were
made against. Recording them and closing the shipment lock only the shipment row, the same lock
the link takes after the storage gate, so the lock order stays storage gate, then shipment. Close
counts the shipment's links under that lock and refuses until the current receipt is verified
and every discrepancy is resolved. None of these touch a specimen, hold or custody record.
A manager's correction appends the next `IncomingReceipt` version under the same lock, linked to
the one it supersedes (one-to-one, so versions form a single line), checks the version the form
was opened on, copies the attachment links forward and repoints the shipment. A correction to a
verified fact (sender, sender's reference, counts, files) leaves the new version unverified and
reopens a closed shipment. Moving arrival past the verification does the same. Other corrections
carry the verification forward with `carried_from`. Shipment locks select the row alone.
A waiter re-reads a row a correction has repointed, and a join would drop it. The verification
report takes a snapshot under the shipment lock. After PDF rendering outside the transaction,
the output and its audit event are saved together only if the same receipt is still closed.
Verification and discrepancy forms name the receipt version staff saw. Both recheck it under
the shipment lock. Database defaults let an earlier application instance add a first version.

Training transitions likewise lock only their own record, check its revision and append protected
history plus field-level audit in the transaction. Staff accounts are protected references;
training records neither grant roles nor gate operational workflows.

Withdrawal escalation adds an immutable instruction linked one-to-one to the original
withdrawal. Its additive migration retains the existing withdrawal kind and all hold links;
reads distinguish the original instruction from the effective kind. Escalation takes the storage
gate and consent lock, checks the revision and writes its audit event in the same transaction.
A conditional database guard rejects reinstatement inserts that violate the escalation-specific
reviewer or chronology checks, including from older application processes during deployment
overlap or code rollback. Keep this migration applied when rolling back code.

### Accounts and access

Use Django's user model extensibility from the first migration. Staff permissions use groups and
explicit capabilities: a role is a group, a capability is a permission, superuser grants nothing in
the application. Admin implies the operational roles but not disposal approval or request
decisions (`approve_disposal`, `approve_distribution`, granted per person). Nobody approves a
disposal they requested or decides a request they created or submitted; the services check that on
the server. Invitation-only access is
the initial assumption; never commit bootstrap credentials. Allauth supplies login, reset,
verification and MFA mechanisms; repository roles and record authorization remain application
policy. Use CSRF protection, secure sessions, HTTPS and explicit trusted hosts/origins.

Institutional sign-in (14.3, 2026-12-22) is prepared for the shared platform. No change
was made in Environmental LIMS. Carry over the sign-in template, provider configuration,
account adapter, URLs, admin inline, dependency extra, tests and help together. The local
staff-role check and exclusion of shared demonstration accounts depend on this product's
account model and must follow the receiving product's staff boundary. The public demo
configures no provider. See [deployment settings](operations.md#institutional-sign-in).
The admin help drawer reserves room for step numbers because admin does not load the
application spacing tokens.

The [allauth OpenID Connect provider](https://docs.allauth.org/en/latest/socialaccount/providers/openid_connect.html)
handles the code exchange. The initial verified email match is read-only until allauth
finishes any local MFA challenge. This preserves local passwords and avoids writing provider
profiles before authentication succeeds. Each link stores a digest of the
[issuer and subject](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)
in the bounded allauth UID field. Email can change or be reassigned. The provider key and
local link ID identify the link in the audit trail. No self-service connection management
or provider credential administration is exposed.

The Biorepository account menu also offers personal access tokens for the read-only
[specimen and box interface](workflows.md#personal-access-tokens-and-specimen-lookup). Allauth
confirms the password or second factor before issuance. The shared form dialog can display
a one-time result before returning to the list. API requests ignore cookies and grid
preferences. The request log adds internal account and token IDs and the result count for
these calls. The list reuses the Specimens register filters and order. Its next link carries
the search, registration cutoff and last sort key encrypted with Fernet, using a key specific
to the token and deployment. A signed but readable link would expose participant codes,
free text or a collection time. No client framework or separate identity store is needed.

Daily summaries are specific to the Biorepository dashboard queues. The account menu
opens allauth's Email addresses page, extended with a personal opt-in. A deployment scheduler
runs the [daily command](operations.md#daily-staff-summaries). The database records an attempt
before mail leaves the application, then records acceptance separately. This favors avoiding
duplicates when a mail server disconnects without confirming delivery.

### Records and history

Store Decimal values with declared scale/precision, original supplied text and units as distinct
data. Events store when they occurred and when they were recorded. Corrections retain actor,
timestamp, reason and prior linkage. Mutations write an attributed audit event
(`core.audit.record_event`, which refuses to run outside `transaction.atomic`) in the same
transaction; background/system actions have an explicit identity. History tables refuse UPDATE and
DELETE by trigger (see [Operations](operations.md)). Separate migration credentials where the host
allows. Application append-only records alone do not prove resistance to database administrators;
stronger tamper evidence is a future policy choice.

Use deployment `TIME_ZONE` for new forms and CSV input; `Repository.timezone` is a recorded setup
copy only. Never reinterpret old records. Specimen and temperature-reading CSV validations retain the
resolved UTC offset with each accepted timestamp. Database comparisons and writes use the equivalent
UTC instant, including when the source offset contains fractional seconds.

Initially store bounded PDFs/attachments in PostgreSQL: each file once, as an immutable attachment
record with metadata and checksum that event versions reference; list queries must not fetch
the bytes. `ATTACHMENT_STORAGE_LIMIT_BYTES` optionally caps the total. A provisional 10 MiB per-file limit and bounded
request sizes keep this practical for a small deployment. Revisit before substantial volume; use
Django storage + private S3-compatible object storage then, with staged writes, reconciliation and
coordinated restore. Never put persistent files on Render's ephemeral filesystem.

PDF rendering accepts only application templates and escaped data, with local approved assets;
deny arbitrary network/file fetching. Start with bounded synchronous work and explicit retryable
failures. Add a standard durable queue only when measured job duration/concurrency requires it; do
not build an ad hoc scheduler.

## User experience

Bootstrap supplies standard controls; a coherent theme and task-oriented shell must deliver a
professional operational workspace (`docs/ui-standards.md`). Tables need readable density, aligned
numbers/units, useful columns, server-side sorting/filtering/pagination and clear identity/status.
Forms need logical groups, explicit units, inline errors, preserved input and keyboard focus.
HTMX preserves feedback/focus and CSRF; serve pinned assets locally. Django admin is restricted
maintenance tooling only.

Page help is versioned plain-text content selected from the authorized response's resolved route,
including distinct form variants. It introduces no record API or database state. The browser keeps
per-account panel visibility and width preferences.
Route-coverage checks require help for every HTML page; downloads and transitions are documented
on their invoking pages. The document-page skill defines the authoring and maintenance standard.

What's new is versioned content too: one entry file per observable change in `changelog.d/`,
read by the What's new page and by `manage.py changelog`, which generates `CHANGELOG.md`
(checked in CI). Deployments have no version tags, so both group by calendar month. Entries ship
with the release, with no network request. Which entries an account has seen is kept in the
browser per account, like the help panel's preferences, so no migration is needed. A browser
without a mark for the account has nothing unread: its first page stores the current entries as seen.

## Deployment and recovery

One Docker web service on Render plus managed PostgreSQL in the same US region is the initial
shape. Docker pins Python, PDF system libraries and fonts; Gunicorn serves the app, WhiteNoise
serves collected static assets. No Redis, worker, separate frontend host or persistent disk.
The public presentation at `/about/` ships with the same service. Only its static HTML and
assets live under the [dedicated WhiteNoise root](https://whitenoise.readthedocs.io/en/stable/django.html#whitenoise-root);
the workspace stays at `/` behind sign-in. The same files are published to GitHub Pages
(`.github/workflows/pages.yml`), which adds the Plausible analytics snippet to the published
copy only; their links are relative so both addresses work. Build assets
and collectstatic during image build; migrate once in a serialized pre-deploy step. Use
backward-compatible migrations while old/new instances overlap; destructive changes need a staged
migration and verified restore path. Rollback of code does not undo a database migration.

Health checks distinguish process health (`/health/`) from database readiness (`/ready/`). Send
structured logs with request identifiers and errors, not record payloads or credentials. Configure
timeouts, connection limits and size limits against actual service capacity. `reset_demo` is the
deliberate synthetic demo reset: it runs only where `ALLOW_DEMO_RESET=true`, only against the
seed's demonstration repository ("Example Biorepository") or an empty database, and only when the
schema matches the release, and it erases and seeds in one transaction. Its schedule lives in
`render.demo.yaml`, a separate Blueprint that the deploy button never uses (see
[Operations](operations.md#public-demonstration)).

Managed database recovery plus periodic encrypted off-provider exports are the minimum planned
backup approach. Prove restore to a separate database and compare custody and audit history before
relying on it. Retention, RPO/RTO, region and the responsible operator remain decisions. Real-data
use needs an operational runbook and tested recovery, not merely a successful demo deployment.

The Render Blueprint (`render.yaml`) describes the web service, database, generated secret and
required inputs. The README button targets
`https://render.com/deploy?repo=https://github.com/openbga/biorepository/tree/main`. It names `main`
because Render otherwise deploys the repository's default branch, which is `develop`. Set `autoDeployTrigger: off` for distributed button instances.
`render blueprints validate render.yaml` needs an authenticated Render workspace; on 2026-11-13 it
accepted `render.yaml`. The public demonstration at <https://vapor-phase.onrender.com/> runs this
shape with the reset job of `render.demo.yaml` (see
[Operations](operations.md#public-demonstration)). See [button requirements](https://render.com/docs/deploy-to-render),
[CLI](https://render.com/docs/cli) and [Blueprint reference](https://render.com/docs/blueprint-spec).

The Blueprint creates paid web and PostgreSQL resources; check [Render pricing](https://render.com/pricing)
before deployment. Storage, outbound bandwidth, build usage and any paid workspace are charged
separately, and a deployment also needs an email provider, off-provider backup storage and a domain.
Free Postgres expires after 30 days and lacks managed recovery, so it is not a durable demo
baseline. Deployers review and approve their own paid resources.

## Verification

Keep work in complete vertical slices (storage, specimens, throughput, distribution, equipment). Shared schema, migrations,
routing and dependencies change in one place at a time.

The combined gate covers: locked install/lint, PostgreSQL tests for roles, custody/history and the
immutability triggers, position uniqueness and concurrency, disposal and distribution gates; migration from
empty and prior schema plus restore; and a browser journey through the first journey in
`docs/product.md`. Inspect professional layout, keyboard navigation and PDF label output. Verify the
container and Blueprint before deploying. Run the checks a change affects; don't add tests that
simply restate templates. Passing synthetic tests is not validation of a repository's process.
Commands are in [CONTRIBUTING](../CONTRIBUTING.md#verify-your-change).

## Open decisions

| Decision | Current assumption / who decides |
| --- | --- |
| Role list, disposal authority and request decisions | Default four roles plus `approve_disposal` and `approve_distribution`; each repository decides (see [product scope](product.md#working-assumptions)) |
| Labels: 2D codes | Code 128 only; a 2D symbology is a new dependency, discuss first |
| Attachments: object storage | PostgreSQL binary columns while bounded; revisit with volume |
| Hosting budget and demo access/reset policy | The deployer approves budget and defines access/reset policy |
| Email delivery, MFA enforcement and account recovery | Allauth mechanisms selected; operating policy and provider are the repository's choice |
| License | AGPL-3.0-only (decided 2026-11-12); canonical GNU LICENSE and dependency notices included |
