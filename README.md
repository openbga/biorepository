# OpenBGA Biorepository: free, open-source biorepository management

[![secret scan](https://github.com/openbga/biorepository/actions/workflows/secrets.yml/badge.svg)](https://github.com/openbga/biorepository/actions/workflows/secrets.yml)

OpenBGA Biorepository is a biorepository management system for one repository organization per deployment,
and an open-source project of BGASoft Inc. It records where every specimen is, what it is, who
handled it and what happened to it, across freezers, liquid-nitrogen vapor-phase tanks, racks,
boxes and positions. Built with Django, PostgreSQL and Bootstrap/HTMX. AGPL-3.0-only.
Source: <https://github.com/openbga/biorepository>.

Status: the repository journey works end to end: storage, specimens, custody, disposal with
approval, labels, bulk import, equipment records, inventory audits, deviations, training, and
distribution from consent records and a request through shipment, receipt and return. Use synthetic data only.

This software supports a repository's own records and quality system; it does not certify
compliance or accreditation.

## What it covers

- **Bench dashboard:** technicians start with specimens to put away or return, disposal and
  distribution work, equipment to check and their own training due. Select a count to open the
  matching register, or select one of the five specimens longest out of storage to see its
  custody record. Technicians who can approve disposals or decide requests also see those queues.
  Managers and administrators can open this page from Manager dashboard.
- **Manager dashboard:** managers and administrators start with decisions awaiting their review,
  the age of the oldest item, unallocated requests, returns and withdrawals to follow up. They
  can open the matching records for expiring consents and agreements, overdue training and
  maintenance, or find free positions in the five units with the least space available by share.
- **Repository status** shows viewers how many records are waiting and how long the oldest has
  waited. Select a count to see the corresponding disposals, specimen requests, reviews,
  check-outs or holds. Viewers can also check expiring agreements and consents, overdue work,
  equipment risks and storage units with the least free space.
- **Storage:** sites, rooms, freezers and LN2 tanks (vapor or liquid phase), racks, towers,
  shelves and boxes, each box with a position grid from a container type. Occupancy is shown per
  unit, rack and box. The storage unit form accepts its nominal temperature in °C to two decimal
  places, including the lower limit of −273.15 °C. Select a Free count in a storage list or on a location record to open
  the available positions there. In **Free positions**, find a rack, shelf or box by its code,
  name, rack path or storage unit code. In **Boxes** and **Free positions**, a rack or shelf filter follows that
  location and its contents if the rack moves during a search or CSV download.
  Open a storage class to find all its active and retired units.
  The storage unit record and the Racks and shelves, Boxes and Free positions registers show full
  rack or shelf paths within the unit. Select a box’s holding path to open that rack or shelf.
  Choose **Boxes in this location** on the rack or shelf to find active and retired boxes there and below it.
  **Specimens in this location** lists the specimens currently stored in those boxes and lets staff export them to CSV.
  From the storage unit record, open **Racks and shelves in this unit** or **Boxes in this unit**
  to search its full inventory, including retired records. Choose **Specimens in this unit**
  to list or export the specimens currently stored anywhere in the freezer or tank. Select a
  specimen’s **Location** in that register or on its record to see its well highlighted in the box grid.
  When adding a rack, shelf or box, choose a location with a free slot of the right kind.
  Open a container type version to find every box using its grid, or a template version to find
  every unit created from its layout. Both registers include retired records when opened this way.
  The Boxes register sorts container types by code and numeric version.
  On an active box, select the **Blocked** count to see each affected position and the recorded
  reason. Select a position label in the list to locate its well in the grid.
  Retired boxes keep their position labels and show every position as unavailable.
  Staff can search or block positions and move boxes and racks with their contents in one
  recorded event. When moving a container or correcting its location, staff choose from locations
  with a free slot that can hold its whole layout. Move and correction forms accept seconds, up to six fractional digits and a UTC
  offset. The Moves table lists all moves for that container, newest first, with the
  exact time and UTC offset of each move. A correction identifies the original move by that time.
  Open History on a storage record and use Next page to see older changes.
  Templates copy up to four levels of racks and shelves, preserving slot numbers and box grids.
  Staff can review the proposed codes before saving. The template form flags repeated keys in the same
  recipe object so a second list of racks or boxes cannot overwrite the first. It also keeps the
  layout on screen if the schema version or a rack or shelf kind needs correction. Storage lists and catalogues offer CSV
  downloads for valid selections of up to 10,000 rows. If a selection grows past that limit before download,
  staff return to the list with their filters and sort order so they can narrow the selection. Each download records
  its row count in the audit trail.
- **Specimens:** registration with an opaque ID (`VP-000123` style) that carries no location or
  participant meaning, a coded participant (no names or record numbers), exact decimal amounts
  with units kept as a ledger, aliquots and derivatives with their lineage. For a new split, the
  parent’s amount ledger keeps the quantity as entered, including trailing zeros. At registration, staff can
  enter collection, processing and registration times to the microsecond and use the source UTC offset
  when a local time occurs twice. The specimen record shows exact collection, processing and registration
  times with their UTC offsets. If the system recorded the registration at a different instant, it
  shows that time too. Administrators and managers can correct collection and processing times with
  the same precision.
  Administrators and managers can browse the history of a specimen catalogue entry from its edit form.
- **Custody:** check-out and check-in with time out of storage computed from the events, custody
  hand-overs, and freeze-thaw counts that record observed thaws and keep an unknown history marked
  unknown. Specimen action forms accept times with up to six fractional digits and a source UTC
  offset. If an entry precedes the latest event, the form shows when that event happened.
  Specimen History shows exact event times and UTC offsets. Both History and Custody events
  identify a corrected custody event by its kind and exact occurrence time. When a
  manager corrects a specimen movement, the form and specimen history identify the original
  movement by its exact time, kind and recorded route.
- **Holds and disposal:** disposal, use and all-use holds; disposal as a request, a decision by a
  different person who holds the approval permission, and a recorded act that frees the position
  and keeps the record. Staff can export the filtered disposal request register to CSV.
- **Throughput:** Code 128 and Data Matrix label PDFs, scan-to-lookup in the top bar, CSV import with a validation
  pass before anything is committed, filters, sorting, pagination and CSV export. Operators can
  review collection and processing times before registration and match each assigned specimen ID
  to its CSV row key and starting file line after registration. If a quoted field is unfinished
  or has extra text after its closing quote, validation identifies the row’s starting line. It also flags
  quantity text over 80 characters so the initial ledger entry can retain the complete value. Staff can
  print labels for every specimen in a committed import, in file order, in groups of up to 200.
  The specimen CSV gives both the time registration occurred and the time the system recorded it, in UTC.
  A repeat upload shows when specimens were last registered from identical file contents, even
  after a later validation. Staff can download the import register to review file states and validation counts.
  Specimen and temperature-reading CSVs flag local times that repeat or are skipped when clocks change.
  Both imports reject timestamps with more than six fractional digits and identify the row and column to check.
  Specimen and distribution lists and catalogues export up to 10,000 matching rows in the
  selected order and show the row limit when staff need to narrow their filters. The audit
  trail records the number of data rows in each download. If a disposal request or specimen import
  selection grows past the limit, the register reopens with the same filters and sort order.
- **Equipment:** a register of the tanks, freezers, monitors and supply dewars that hold or watch
  the specimens, tied to their storage units; service events (maintenance, calibration, repair,
  mapping, qualification) with a complete service history and links from due dates to the events
  that set them; an LN2 level and fill log;
  temperature readings entered or imported from CSV; and temperature excursions reviewed by a
  second person, with the specimens that were in the unit captured when one is closed. Operators
  can select affected specimens and place manual holds with a reason. Staff can browse the full audit
  history on equipment and excursion records. Each excursion lists every effective temperature
  reading from its start through its end, or through now for an ongoing excursion. Staff can filter and export
  readings with no recorded limits. Logger CSV validation flags missing or repeated headings and
  rows with the wrong number of cells. It also flags probe positions over 80 characters and notes
  over 4,000 before staff record any readings. From the Imports tab, staff can review every reading in a checked
  CSV in file order and export the filtered register of logger files. Recording the file rechecks each row’s
  equipment and optional monitor. If either is retired or its current kind is ineligible, the form
  identifies the row and the whole file stays uncommitted. A committed file links to its
  current readings, including corrections, for review or CSV export. The preview, readings list,
  equipment record and excursion show measurement times with fractional seconds and the UTC
  offset. Staff can enter a reading at that precision and correct other details without changing
  its measurement time. The readings CSV includes the exact measurement time in UTC.
  If an equipment, inventory audit, deviation or training CSV exceeds 10,000 rows at download
  time, staff return to its register with their filters and sort order so they can narrow the selection. The limits,
  low levels and due dates are the repository's own: the product sets none, and it does not
  monitor or raise alarms.
- **Inventory audits:** check one box against a saved inventory snapshot, enter observations
  manually or load a normalized scanner CSV for review, and retain discrepancies with an
  explanation. Completed and cancelled audits remain on record; an audit never changes specimen
  locations. CSV import uses the project format, one box at a time; device-specific formats
  require conversion. Staff can export the filtered inventory audit register with the full
  creation reason for each audit.
- **Deviations:** report an issue, record investigation, corrective action and effectiveness
  evidence, then submit for a separate manager's review. Optional links connect a report to an
  excursion or inventory audit. Corrections, returns and reopening retain the earlier values and
  reasons. Staff can download the filtered deviation register as a CSV for review meetings.
  Review changes no specimen status or hold.
- **Training:** staff assignments with explicit due dates, completion evidence, trainer/provider,
  optional competency assessments and renewal dates. Managers record corrections and cancellation
  with retained history. Staff can filter the register and export matching rows to CSV. Records do
  not grant permissions or certify qualification.
- **Distribution:** studies that govern collections, consent records by scope category with
  withdrawal (which holds the participant's specimens and lists material already sent), escalation
  to destruction while retaining those holds, specimen
  requests decided by a different person who holds the request decision permission, allocation
  against what the records permit, pick lists, shipments with the shipper's declarations and
  manifests frozen at dispatch, receipt confirmation, returns held for a manager's review, and
  agreements (MTA, DUA). Each study, consent, agreement, request and shipment has a browsable
  audit history. Administrators and managers can also review changes to distribution catalogue entries.
  Specimens that leave are recorded as distributed, and their time away is
  kept apart from time out of storage. The software records what the shipper declares and what the
  repository's records say; it never classifies a shipment or decides consent, and nothing is
  emailed.
- **Platform:** sign-in with optional authenticator-app two-factor, four staff roles
  (administrator, repository manager, technician, viewer), announcements, an append-only
  audit trail with the values before and after and a reason, in-application help for every page,
  light and dark themes. Cancelling a form opened from an action menu returns keyboard focus
  to the menu button. On Record retention, staff can read every revision of the repository’s
  statement and the reason it changed.

Corrections add a record with a reason. Events (custody, moves, check-outs, disposals) are
append-only and specimens are never deleted. [Workflow rules and limits](docs/workflows.md)
describes each of these in more detail, and what is not built: requester accounts, monitoring and
alarms come later (see [product scope](docs/product.md)).

![Manager dashboard showing three disposal approvals, one specimen request and one deviation awaiting a decision, followed by an approved request awaiting allocation and a return awaiting review](docs/images/dashboard.png)

![A cryobox as a position map under its storage path: occupied, on-hold and free positions](docs/images/box.png)

![A specimen record with its custody events and thaw records](docs/images/specimen.png)

![A liquid-nitrogen tank's equipment record: its facts, limits and due dates, with links to service events, LN2 log, readings and excursions](docs/images/equipment.png)

![A specimen request with its progress panel: prepared, decided and allocated, with specimens picked and a shipment in preparation](docs/images/request.png)

Screens show the synthetic demo data.

## Hosted demo

Open the [OpenBGA Biorepository demo](https://vapor-phase.onrender.com/) on Render and sign in with one of
the demo accounts listed on its sign-in page. The [demo presentation](https://vapor-phase.onrender.com/about/)
is available without signing in. The demo is public and is erased and seeded again every day with
the full synthetic repository, so enter synthetic data only. See
[Public demonstration](docs/operations.md#public-demonstration) for how it is run.

![The sign-in page of a public demonstration, listing the shared demo accounts by role](docs/images/signin.png)

## Try it with Docker

Requires Docker with Compose. This builds the application image and runs it with a local
PostgreSQL database in development mode, reachable only from your machine. It is for evaluation,
not for real repository data.

```sh
git clone --branch main https://github.com/openbga/biorepository.git
cd biorepository
docker compose --profile app up --build -d
# Choose a private password (at least 12 characters) for the synthetic demo accounts.
read -s DEMO_PASSWORD; export DEMO_PASSWORD
# --full loads a synthetic working repository; without it you get the accounts and a short journey.
docker compose --profile app exec -e DEMO_PASSWORD web python manage.py seed_demo --full
```

Open <http://127.0.0.1:8000> and sign in as `demo_admin`, `demo_manager`, `demo_technician` or
`demo_viewer` with that password. Stop it with `docker compose --profile app down`; add
`--volumes` to delete the trial database.

## Local development

Requires Python 3.14, [uv](https://docs.astral.sh/uv/) and PostgreSQL 17. Docker Compose can run
the development database on port 55434. Commands below use the Unix shell:

```sh
uv sync --frozen
docker compose up -d db
export DEBUG=true
export DATABASE_URL=postgresql://vapor:vapor@127.0.0.1:55434/vapor
uv run python manage.py migrate
uv run python manage.py setup_repository --repository-name "Example Biorepository" \
  --admin-username owner --admin-email owner@example.invalid
# Supply a private, unique demo password (at least 12 characters) in the environment.
read -s DEMO_PASSWORD; export DEMO_PASSWORD
uv run python manage.py seed_demo
uv run python manage.py runserver 127.0.0.1:8000
```

Open <http://127.0.0.1:8000>. Seed accounts are `demo_admin`, `demo_manager`, `demo_technician`
and `demo_viewer`, using the supplied password. The organization is "Example Biorepository". The
seed is explicit and idempotent: it never resets existing passwords or deletes records. It
refuses an existing non-demo repository, so run `setup_repository` with a real name only on a
database you will not seed. No seed or reset runs during normal deployment.
Add `--full` for a synthetic working repository of about 350 specimens with their custody,
equipment and distribution history, made through the application's own services
([contents](docs/workflows.md#demonstration-accounts-and-reset)). It takes from about 30 seconds
to a minute and a half, depending on the machine, and adds nothing when run again.

For a public demonstration, `seed_demo --announce-accounts` also posts an announcement on the
sign-in page that lists the manager, technician and viewer accounts and `DEMO_PASSWORD`, where
anyone can read them. It leaves out `demo_admin`, which manages announcements and accounts, and
refuses to run while `DEMO_PASSWORD` opens that account: set a different `DEMO_ADMIN_PASSWORD` (at
least 12 characters) before the first seed. The listed accounts become shared demonstration
accounts: whoever signs in cannot change their password, email addresses or two-factor settings.
A database that is emptied and seeded again gets the same announcement back; on an existing
database the seed leaves an announcement an administrator changed or withdrew as it is.
`reset_demo` erases a demonstration database and seeds it again on a schedule (the public
demonstration uses `--full`); see
[Public demonstration](docs/operations.md#public-demonstration). It is never part of a
repository's deployment.

Disposal approval is the permission `accounts | approve_disposal`, and deciding specimen requests
is `accounts | approve_distribution`. The seed grants both directly to `demo_manager`; neither is
granted to any group or restored on rerun, so a visitor can create a request as the technician and
decide it as the manager. Administrator or superuser status alone grants neither.

`.env.example` documents settings; Django does not automatically load `.env`. Never commit secrets.

To check a change, see [Verify your change](CONTRIBUTING.md#verify-your-change).

## Set up your repository

On a fresh database, configure `DATABASE_URL`, `SECRET_KEY`, `TIME_ZONE` and the production host/
HTTPS settings from `.env.example`, then run:

```sh
uv run python manage.py migrate
uv run python manage.py setup_repository --repository-name "Your Repository Name" \
  --admin-username owner --admin-email owner@repository.example
```

The command prompts privately for the password, or accepts `SETUP_ADMIN_PASSWORD` from the
environment. It creates the repository record, the role groups and the first administrator.
Reruns retain passwords, existing roles and granted permissions. `--update-repository` explicitly
renames the repository; `--sync-timezone` records a changed deployment `TIME_ZONE`. Keep demo
seeding separate from a real repository database.

Sign in at `/accounts/login/`. The owner manages users and group membership at `/admin/`.
Signed-in users may optionally enrol an authenticator app from the account menu's
"Two-factor authentication" page (`/accounts/2fa/`). MFA is not enforced; the repository chooses
its enforcement and account-recovery policy. The first owner has the `admin` role;
`createsuperuser` alone does not assign a repository role.

Roles and what each can do are described in
[Setup, roles and the repository record](docs/workflows.md#setup-roles-and-the-repository-record);
the separate permissions in [Disposal approval](docs/workflows.md#disposal-approval) and
[Request decisions](docs/workflows.md#request-decisions).

Account administration requires a superuser and is separate from repository roles. To add a role
to an existing owner from the service shell, use `setup_repository --admin-username owner --role
admin` (or another role); this adds membership without removing other roles or restoring
permissions.

## Deploy to Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/openbga/biorepository/tree/main)

The Blueprint packages a Docker web service (`vapor-phase`) and PostgreSQL 17
(`vapor-phase-db`); these resource names predate the product's current name and are kept so
existing instances are unchanged. **It creates paid resources:** review and accept the current charges in your
Render account before deploying. For a private fork, authorize Render's GitHub App to access the
source. Distributed instances do not automatically deploy upstream changes.

The Blueprint generates `SECRET_KEY` and wires `DATABASE_URL`. The app derives its allowed host
and trusted HTTPS origin from Render's `RENDER_EXTERNAL_HOSTNAME`; no manual origin input is
needed for the Render domain. Set comma-separated `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`
for additional custom domains/origins. HTTPS and secure cookies are enabled when `DEBUG=false`.
Set SMTP settings/`EMAIL_BACKEND` for real reset and sign-in-code mail; the packaged default
disables mail delivery until configured. In the service shell, run
`python manage.py setup_repository --repository-name "Your Repository Name" --admin-username owner --admin-email owner@repository.example`
and follow the [repository setup steps](#set-up-your-repository). Never embed passwords in the
image or Blueprint.

Build collects static assets; pre-deploy runs migrations once. Health endpoints are `/health/`
(process) and `/ready/` (database). No user uploads should be written to the ephemeral filesystem.
Back up PostgreSQL, retain encrypted off-provider exports, and prove restoration before real use;
see [Operations](docs/operations.md). Use compatible staged migrations: redeploying old code
does not roll back a changed database.

Authenticated validation, without provisioning: `DO_NOT_TRACK=1 render blueprints validate
render.yaml` after `render login` and workspace selection.
See [Render's deploy button documentation](https://render.com/docs/deploy-to-render).

## Documentation

| Document | What it covers |
| --- | --- |
| [Workflow rules and limits](docs/workflows.md) | What each workflow does and the limits to know before relying on it |
| [Product scope](docs/product.md) | What the product must do, the domain rules behind it and their sources |
| [Architecture](docs/architecture.md) | Stack, integrity and authorization design, deployment shape |
| [Operations](docs/operations.md) | Backup, restore, recovery and logs for a self-hosted deployment; running a public demonstration |
| [UI standards](docs/ui-standards.md) | Layout, navigation, table and form conventions |
| [Third-party notices](THIRD_PARTY_NOTICES.md) | Licences of bundled and required components |

Inside the application, the documentation icon at the top right opens help for the current page.

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the ground rules, setup and
checks, and the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately as
described in [SECURITY.md](SECURITY.md). [AGENTS.md](AGENTS.md) holds the working rules for AI
coding agents.

## Project and support

OpenBGA Biorepository is an open-source project of [BGASoft](https://bgasoft.com), a laboratory software company, and part of [OpenBGA](https://github.com/openbga).

**Community use.** There is no licence fee and no per-user or per-module pricing. The source is published under AGPL-3.0-only, so anyone may use, study, change and share it under that licence. The software is provided as is, and the project does not include a support commitment: issues and pull requests are welcome and are answered on a best-effort basis.

**Enterprise support.** BGASoft offers optional paid hosting, support, implementation and validation for organizations that run this software: see [OpenBGA at BGASoft](https://bgasoft.com/openbga/) and [open-source support](https://bgasoft.com/services/open-source-support/). Are you looking for support? Contact [bgasoft.com](https://bgasoft.com). Please do not use GitHub issues for support requests of that kind.

## Licence

Copyright (C) 2026 BGASoft Inc. and OpenBGA contributors.

OpenBGA Biorepository is licensed under the GNU Affero General Public License version 3 only
(AGPL-3.0-only); see [LICENSE](LICENSE) and [NOTICE](NOTICE). If you run a modified version for
users over a network, AGPL section 13 requires offering them its source: set `SOURCE_CODE_URL` to
your published source so the "Source code" link in the application footer points to it.

OpenBGA, OpenBGA Biorepository and their logos are trademarks of BGASoft Inc. The licence
does not grant permission to use them (AGPL-3.0 section 7(e)), except as needed to describe the
origin of the software.

Dependency licenses remain their respective owners' terms; preserve notices when distributing
(see [Third-party notices](THIRD_PARTY_NOTICES.md)).
