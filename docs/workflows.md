# Workflow rules and limits

What the application does today, and the limits a repository should know before relying on it.
It covers the platform (sign-in, roles, announcements, the audit trail, the demonstration
tooling), storage, specimens, custody, disposal, bulk import and labels, equipment records
(service events, the LN2 log, temperature readings and excursions), and distribution (studies,
consent records and withdrawal, requests, allocation, shipments, receipt, returns and
agreements), as built. The help panel
inside the application describes every page, field and action; this is the overview.
[Product scope](product.md) explains why the rules exist. Items that product scope lists as
working assumptions or defaults are choices a repository should check against its own policy;
they are marked "default" below. OpenBGA Biorepository supports a repository's own records and quality system. It
does not make a repository compliant, accredited or certified.

## Time zones

Times are interpreted in the configured deployment `TIME_ZONE` and stored with time zone support.
CSV times without an offset use `TIME_ZONE`. Specimen and temperature-reading imports flag a
row if the local time repeats or falls in a skipped interval. Staff can supply the recorded
UTC offset for a repeated time or check a skipped time against the source. An explicit offset
identifies the instant. `Repository.timezone` is a recorded setup copy, not a parsing override;
`setup_repository --sync-timezone` aligns it with the setting.

## Setup, roles and the repository record

`setup_repository` creates the repository record (one per deployment), the four role groups and
the first administrator. It is safe to rerun: it creates what is missing and never resets a
password or removes a role. Explicit flags rename the repository, align the time zone or add roles
to a named existing account, and each change is audited against the named administrator.

The roles are `admin` (Administrator), `manager` (Repository manager), `technician` and `viewer`.
Admin implies the other three. The list is a default: few sources describe biorepository roles
(see product scope). Superuser status opens the Django administration site only;
it grants no role. There are no client or portal accounts.

| Work | admin | manager | technician | viewer |
| --- | :-: | :-: | :-: | :-: |
| Read storage, specimens and their history, lists, exports, labels | yes | yes | yes | yes |
| Read change history for specimen and distribution catalogue entries | yes | yes | no | no |
| Register, place, relocate, check out and in, hand over, split, record use and thaws, place holds, request and record disposal, import specimens, move a box or rack | yes | yes | yes | no |
| Define storage (sites, units, racks, boxes, templates, grids), block positions, retire storage, manage specimen catalogues | yes | yes | no | no |
| Correct a specimen, a custody record, a thaw record or a recorded move; adjust or reverse an amount; release a hold | yes | yes | no | no |
| Register equipment, change its status, close, return or reopen an excursion | yes | yes | no | no |
| Record service events, LN2 entries and temperature readings, import readings, open, edit and submit an excursion, add notes | yes | yes | yes | no |
| Define studies, link collections, record consent and withdrawal, manage agreements, institutions and investigators, allocate specimens, release allocations, cancel, reopen or close a request, cancel a shipment, correct a receipt, review a return | yes | yes | no | no |
| Record incoming shipments, link specimens, verify, resolve discrepancies and close a shipment | yes | yes | yes | no |
| Correct incoming receipts and manage participant files | yes | yes | no | no |
| Create, edit and submit a request, pick, put back, build, pack and dispatch a shipment, record notifications, receipts and returns, add notes | yes | yes | yes | no |
| Record and correct collection retention reviews and manage disposal reason categories | yes | yes | no | no |
| Approve or reject a disposal | explicit permission and an operating role | | | |
| Approve, reject or return a specimen request | explicit permission and an operating role | | | |
| Announcements, record retention statement | admin (the statement also needs superuser) | no | no | no |

Every server-side read and write checks the role again; a hidden or disabled button is never the
protection.

## Daily staff summaries

When your repository offers daily email, open your account menu and select **Email addresses**.
Check that your primary address is verified, then choose **Turn on daily summary**. Choose
**Turn off daily summary** on the same page to stop. If you change your primary address,
summaries follow the verified address that matches your account.

The scheduled check uses your current home dashboard and permissions. For example, a manager
with one request to decide sees **Requests awaiting my decision** with a count of 1, the age
of the request and a link to that list. The email omits empty queues, specimen details,
participant codes and notes. If all queues are empty, you get no email. The lists show current
records when you open them, so their counts may have changed.

## Personal access tokens and specimen lookup

From your account menu, open **Access tokens** and choose **New access token**. Give it a
name and a lifetime of 1 to 365 days (default 90). Confirm your current password or enter a
fresh two-factor code if enrolled. Copy the value before closing the dialog. Only its hash
is stored. Each staff member can have five active tokens. Shared demonstration accounts
cannot create or use them. To try this locally, seed without `--announce-accounts`.

Use the specimen ID, including the prefix and leading zeros. Send the token only in the
Authorization header over HTTPS. For example, with the value supplied to the shell in
`SPECIMEN_TOKEN`, pass the header to curl on standard input so the value stays out of
its command arguments.

```sh
printf 'Authorization: Bearer %s\n' "$SPECIMEN_TOKEN" |
  curl --header @- https://repository.example.invalid/api/v1/specimens/VP-000001/
```

A successful GET returns one JSON object. A synthetic example follows.

```json
{
  "specimen_id": "VP-000001", "type": "PLASMA", "container": "CRYOVIAL-2ML",
  "status": "available", "quantity": "0.123456", "unit": "mL", "parent_id": null,
  "storage": {
    "site": "EXAMPLE", "room": "CRYO", "unit": "VP-01",
    "nodes": ["T-01", "T-01-S1"], "box": "BOX-001", "position": "A1"
  },
  "holds": ["use"], "identifiers": [{"kind": "TUBE", "value": "TUBE-007"}]
}
```

The quantity is an exact decimal string in the recorded unit. The parent ID for a primary
specimen and the storage object for a specimen without a position are null. Holds list active
scopes only. Identifiers include current values only. Disposed records remain readable.
The response omits participant, collection and processing details and staff notes.

| HTTP status | Meaning |
| --- | --- |
| 400 | Invalid parameters, filters too long to page or too many matches. Check `fields` or narrow the search |
| 401 | Missing, unknown, expired or revoked token, inactive account or shared demonstration account |
| 403 | The owner no longer has a staff role |
| 404 | No readable specimen with that ID or active box with that code |
| 405 | Only GET is allowed |

Each call checks current access without a browser session and writes an [access log entry](operations.md#logs).
**Last used** counts authorized calls including invalid searches and missing records. Signing out or
changing a password leaves tokens in place. **Revoke** ends access immediately. Administrators
can review all tokens and must give a reason to revoke another person’s token. Both creation
and revocation are audited.

### Specimen lists and box positions

Existing and new tokens can read all four routes. Use the same bearer header as above on every
GET, including **`/api/v1/openapi.json`** for the OpenAPI 3.1 description. It lists the filter
names and formats for this deployment, including repository-defined fields.

To list available plasma in one storage unit, apply the filters on **Specimens**. Copy the
`type` and `storage_unit` values from the register URL. Both are UUIDs, unlike `box` and
`participant`, which take codes. Use `participant_link=linked` to find specimens with a
participant code. Add `participant` to narrow the results to one code. Use
`participant_link=none` for specimens without a participant. Combining that choice with
a `participant` code returns HTTP 400.

Use `visit_link=linked` to find specimens linked to any planned visit across studies,
including retired visits. Use `visit_study` with the study UUID from the register URL to
search one study or `visit` with a visit UUID to search one visit. You can also use either
UUID on its own. Choosing a visit from a different study returns HTTP 400.

Use `visit_link=none` for all unlinked specimens, `visit_link=label_only` for those
with a label or `visit_link=blank` for those without one. Combining any unlinked search
with a study or visit UUID returns HTTP 400. Use `visit_label` to match recorded text.
Combining a label with `visit_link=blank` also returns HTTP 400.

This example uses synthetic UUIDs.

```sh
printf 'Authorization: Bearer %s\n' "$SPECIMEN_TOKEN" |
  curl --header @- --get https://repository.example.invalid/api/v1/specimens/ \
    --data-urlencode status=available --data-urlencode sort=-registered_at \
    --data-urlencode type=00000000-0000-4000-8000-000000000001 \
    --data-urlencode storage_unit=00000000-0000-4000-8000-000000000002
```

- Send each filter once. The default sort is `accession`. Prefix a sort with `-` for descending
  order. Choose `per_page=25` (default), `50` or `100`. Browser preferences do not apply.
- The response gives the matching `count`, a `results` array of the specimen objects shown above
  and a `next` link. Follow that relative URL unchanged on the same host with the same token
  until `next` is null. A new registration after the first page stays out of that search.
  Changes to existing records are live and can change membership or order.
- Narrow searches with more than 10,000 matches. For invalid parameters, HTTP 400 names the
  fields, for example `{"detail":"Invalid parameters.","fields":["status"]}`. An unknown
  parameter gives `query`. For an invalid `cursor`, restart the search. If the next link would
  exceed the server’s request limit, shorten the filters and try again.
- Keep search URLs private. Filters can contain participant codes. The application access log omits the query string.
  Next links keep the search terms encrypted.

**`GET /api/v1/boxes/BOX-001/`** looks up an active box even if a rack has the same code.
Retired boxes return 404. The response includes the path, dimensions and positions in row and
column order. An occupied position stays occupied even if the specimen ID is unavailable
(null). Here is a synthetic grid.

```json
{
  "path": {"site":"EXAMPLE","room":"CRYO","unit":"VP-01","nodes":["T-01"],"box":"BOX-001"},
  "grid": {"rows":1,"columns":3},
  "positions": [
    {"row":1,"column":1,"label":"A1","state":"occupied","specimen_id":"VP-000001"},
    {"row":1,"column":2,"label":"A2","state":"blocked","specimen_id":null},
    {"row":1,"column":3,"label":"A3","state":"free","specimen_id":null}
  ]
}
```

## Disposal approval

Approving or rejecting a disposal needs the explicit permission `accounts | approve_disposal`,
which no role group carries: a superuser grants it to a named person or group in the Django
administration, and it is not implied by the admin role or by superuser status. The person must
also hold an operating role. Nobody approves their own request, whatever their permissions; the
service refuses it under the specimen's lock. See [Disposal](#disposal) for the workflow.

## Request decisions

Deciding a specimen request (approve, reject or return it for changes) needs the explicit
permission `accounts | approve_distribution`, granted per person in the Django administration like
disposal approval; no role group carries it and neither the admin role nor superuser status
substitutes for it. The person must also hold an operating role, and nobody decides a request they
created or submitted. The decision records a reason, the committee's own reference and any
conflict of interest the committee noted; the software does not judge scientific merit. A
rejection is final and, in the same step, releases any specimens still allocated to the request
(with their holds) and cancels its draft shipments. See [Distribution](#distribution).

## Audit trail and corrections

Every change to an account, group, announcement, storage definition, specimen or event writes an
attributed audit event with the values before and after and the reason, in the same transaction as
the change. Password and authenticator secret values are never recorded. History tables are
append-only: a database trigger raises an error on `UPDATE` or `DELETE`, so a correction adds a
record with a reason and the earlier value stays visible. The trigger does not stop `TRUNCATE`,
`DROP` or a database owner disabling it; see [operations](operations.md). Specimens and their
events are never deleted; the database refuses it.

## Storage

Storage is a hierarchy: **site → room → storage unit → (rack, tower, canister or shelf, up to four
levels) → box → position**. A unit has a storage class (cryogenic, ultra-low, refrigerated or
ambient by default; classes are data), a technology (LN2 vapor phase, LN2 liquid phase, mechanical
or ambient) and a nominal temperature in °C. Technology and temperature are recorded as stated.
They are never used to refuse a record: the product records where material is kept, it does not
judge whether that is cold enough.

**Defining storage.** Admin and manager create sites, rooms, units, nodes and boxes. A node
holds either other nodes (tower, canister and rack hold shelves; a shelf holds racks) or boxes.
A box takes its positions from a container type: rows, columns, a label scheme (letters and
numbers such as A1, or numbers only) and a fill order. A **template** is a versioned recipe of one
unit with its layout; applying it creates the unit, nodes, boxes and positions together or not at
all. Codes are upper-case ASCII and cannot change; names, a site's time zone and a unit's class or
temperature can, with a reason. A container type or template that already has a code gets a new
version rather than a rewrite, and a template version used to create a unit is frozen.

**Positions and occupancy.** A position holds one specimen. A database constraint enforces that,
and every placement re-checks it under a lock, so two people storing into the same position cannot
both succeed: the second is refused as occupied. A manager can **block** an empty position (for
example a cracked well) with a reason; a blocked position cannot receive a specimen and is not
counted as free. Occupancy is shown per unit, rack and box, and the free-position list finds room
by unit, rack or box.

**Moves.** A box moves to a node with box slots; a node moves, with everything under it, to the top
level of a unit or into another node. One move is one recorded event that lists every item carried
and the path before and after. **Moved at** defaults to the time the form opened, including its UTC
offset. Enter the occurrence in repository time or with its source offset, with up to six digits
after the decimal point. During a repeated hour, include the offset. Admin, manager and technician can move. Only the container's latest
move can be corrected, once, and only by admin or manager, by a new compensating move linked to the
wrong one; the wrong record stays. A move is a location update, not a check-out: material that
leaves storage is checked out.

**Emergency transfers.** An operating role can move up to 200 top-level racks or shelves
between units in one save. Each keeps a movement record for its contents. Holds leave this
protective move available. The transfer shows what is still away. A return proposes the
original slots and identifies any that are occupied. If any selected move is invalid, none
of those moves is saved.

**Retiring.** An empty box, a node with no active children or a unit with no active nodes can be
retired, with a reason and attribution. Retired storage stays on record and cannot receive anything.
Storage is retired, never deleted, in the application.

**Chronology.** Every storage and specimen event stores when it happened and when it was recorded.
The time of occurrence cannot be in the future and cannot be earlier than the latest event recorded
for that item. A container cannot be recorded as moved before the last recorded movement of anything
inside it, including items that have since left, and an item cannot be placed in a box before that
box's, or its rack's, last move.

**Concurrency.** Storage-changing operations take one repository-wide lock, always first, and
records carry a revision. A form opened before another person changed the same record is refused as
stale and nothing is saved. A box or rack move also checks a repository-wide storage revision, so
any placement or move elsewhere makes an open move form stale and it reloads. This is simple and
correct for one repository; it serializes writes.

## Specimens

**Identity.** The system assigns each specimen an ID such as `VP-000001` from a database sequence.
It is unique, never reused, and carries no meaning: no location, participant, study or date. Gaps
are normal. The ID is the only thing printed on a specimen label.

**Catalogues.** Specimen types, container types (with an optional nominal capacity), quantity units
(case-sensitive codes such as `mL`, `uL`, `count`), participants, collections, identifier kinds,
collection methods, additives and preservatives, and processing methods are managed by admin
and manager. A participant is a coded identifier such as `P-000123` and nothing else: no
name, contact, record number or birth date is stored, and free-text fields warn against typing
identifying text. A collection is a plain grouping until a study governs it (see
[Distribution](#distribution)). A catalogue entry that a specimen uses keeps the fields that would change its meaning (a unit's
code and dimension, for example). To review who made a change and why, admin and manager
can open the entry’s edit form and select **Change history**. Page 1 contains the latest
changes. Each page shows up to 50 entries in chronological order.

**Other identifiers.** Staff with an operating role can record one current value per kind at
registration, on the specimen or separately for each child of a split. Children inherit no
identifiers. A kind may require unique current values. An administrator or manager can end a
value with a reason. The history keeps it and the top bar stops matching it.

**Registration.** Admin, manager and technician register a specimen with type, container, an exact
amount with its unit, collection time, optional processing start and completion, an optional
participant and collection, the thaw count before registration (a whole number, or unknown) and
optionally a storage position, all in one transaction. The amount is a decimal, never a binary
float; the text as supplied is kept beside it. The collection time cannot be in the future,
processing cannot start before collection or finish before it started, and the registration cannot
precede collection or the completion of processing. Enter collection, processing and registration
times with up to six digits after the decimal point for fractional seconds. A time without an
offset uses the repository time zone. If clocks went back, use the source UTC offset to identify
which occurrence you mean. The custodian defaults to the person registering the specimen.
Registration is also how a received specimen enters the system unplaced, to wait for a position.

**Specimen fields.** A manager or administrator can define optional descriptors under Specimen
catalogues. Staff can record them at registration or fill gaps from the specimen record. A
manager or administrator replaces a recorded value through Correct specimen with a reason.
Retiring a field or option preserves earlier entries. At a split, aliquots copy the current
values of applicable fields marked to pass to aliquots, excluding retired fields and options.
Derivatives start without values. Later corrections never propagate to other specimens.

**Collection and processing details.** Staff can choose the collection method, additive or
preservative and processing method and enter the repository’s procedure number and version
and a visit label. These details are optional. Leave unknown values blank. Keep identifying
information out of both text fields. The specimen record shows elapsed time from collection
to the start of processing when both times are known.

**Correcting times.** Admin and manager open **Correct specimen** from the record. The collection
and processing fields show repository-local times with their full stored precision and numeric UTC
offsets. Enter up to six digits after the decimal point for fractional seconds. Use an explicit
offset for a local time that occurred twice. An unambiguous repository-local time can be entered
without an offset. Enter a reason to keep with the earlier and new values in the history.

**Amounts.** The amount on hand is a ledger of additions and removals, never an edited number.
Entries are the initial amount, consumption (material used or lost, only while the specimen is in
hand), derivation into children, a manager's signed adjustment, a reversal and the final disposal
debit. An amount cannot go negative. A consume or adjust entry can be reversed once by a manager,
by a new entry at the current time. When the amount reaches zero the specimen's status becomes
**exhausted**; it keeps its position and is not disposed. Statuses are available, exhausted,
disposed and distributed (see Distributed below).

**Placement and check-out.** A specimen is placed in a free, active, unblocked position. Check-out
records who takes it, where it is going and why, frees its position and starts the clock. A
specimen has at most one open check-out. Check-in returns it to a free position, recorded with the
person returning it. Handing a specimen to another person without moving it is a custody transfer.
Recipients are active staff in any role. Each custody event keeps who handed over, who received and
the time it happened. The Custody events table shows this time in the repository time zone, with
seconds, any fractional seconds and the UTC offset. A correction row also shows the kind and exact
occurrence time of the event it corrects. Specimen History uses this precision for every entry
and for the event named by a custody correction. When recording a specimen action, keep the time the
form opened or enter the observed time with up to six fractional digits. Include the source UTC
offset when clocks repeat a local time.

**Several specimens at once.** An operating role can store, check out, check in or relocate
up to 200 specimens together. The pull list records a print. Check-out needs confirmation
of the selected specimens. Storage, check-in and relocation propose positions in one box.
A proposal reserves no position. A failed row stops the entire save. Each successful save
adds a separate history entry for each specimen.

**Time out of storage** is computed from the events and never typed: the sum of closed check-out
periods plus the running one, with a disposal or a dispatch closing an open period. A returned
specimen opens a period again until it is checked in. The time between registration
and first storage is shown separately and is not counted as a check-out. No limit is applied: a
check-out that has run for weeks is shown with its age and is not flagged by any threshold,
because the product has none (thresholds are the repository's own; see product scope).

**Time away.** From a dispatch to a return, a distributed specimen is outside the repository's
custody. That time is listed on the record as time away, with the destination, and is not counted
as time out of storage.

**Freeze-thaw.** A thaw is recorded when it is observed, never inferred from leaving a freezer, the
time away or the destination. Check-in asks whether a thaw was observed: yes records one thaw, no
and not known record none, and the answer is kept on the check-in. A thaw seen at another time is
recorded on its own. The count shown is the known count before registration plus the thaws
recorded since; a specimen registered with an unknown history says so ("unknown before
registration; N recorded thaws") rather than starting at zero. Aliquots inherit their parent's
count or its unknown history. Thaws while a specimen was away are unknown unless the recipient
reported a count when it came back; an unreported period keeps the total at "at least N" and shows
the dates it covers. A child of a parent whose count is not fully known inherits every recorded
thaw and starts from an unknown baseline. A manager corrects a thaw record by a new record that points at the
earlier one (an observed thaw counts 1, or 0 if it did not happen).

**Aliquots and derivatives.** A specimen that is checked out, or has never been stored, can be split
into 1 to 50 new specimens, each with its own ID, container, amount and optionally a position, and
the parent is reduced by what was consumed, all in one transaction. For new splits, the parent’s
**Amount ledger** keeps the text from **Taken from the parent** in the **Entered as** column,
including trailing zeros. **Change** shows the debit in the parent’s unit. Aliquots keep the parent's type
and unit and their amounts add up to the amount consumed; any process loss is a separate consumption
entry. Derivatives may have another type and unit (for example an extract measured in µL from material
measured in mL), with no conversion implied. Children take the parent's participant, collection, collection time,
custodian and thaw history and have one immutable parent. A specimen with nothing left or under a
use or all-use hold cannot be split. A manager can fill in the participant or collection of a
primary specimen registered without them, for the whole family at once, with a correction for each
member; it never overwrites a value already recorded.

Each child keeps the collection method, additive or preservative and visit label at the split.
Aliquots also keep the processing method. For derivatives choose that method on the split
form or leave it unknown. Each child stores the split’s **Procedure** as its reference, falling
back to the parent’s reference when blank. Admin and manager can correct any of these five
details with a reason on one specimen. Its history retains the earlier value and the other
specimens in the family keep their own values.

**Holds.** Any operating role can place a hold; only a manager (admin or manager) releases it, with
a reason. Holds stack and each is released separately. A **disposal hold** blocks requesting,
approving and recording a disposal. A **use hold** blocks check-out, splitting, consumption,
hand-over and dispatch, and leaves disposal possible. An **all-use hold** blocks all of those and
disposal. A hold never blocks a protective relocation, a check-in or a correction, and it does not
pass to the specimen's children or parent.

A hold that carries a reference (an allocation to a request, a consent withdrawal, a return) is
placed and released by that workflow and shows "Released through its workflow"; the generic release
refuses it. A hold without a reference is a manual hold.

**Distributed.** A specimen leaves the repository's custody only through a dispatched shipment. The
dispatch is a custody event with no staff recipient and the destination, debits everything on hand
as a distribution, sets the status to distributed and closes any open check-out. While distributed
a specimen cannot be placed, relocated, checked out or in, handed over, split, consumed, adjusted,
thawed or disposed; it can still be held, corrected and annotated, and a disposal request that is
already open can still be rejected or cancelled. Its record reads "Outside the repository" with
where it was sent. The only way back is a recorded return (see [Distribution](#distribution)).

## Retention reviews

The dashboard links to collections whose next review is overdue or due within 60 days.
An administrator or manager records the outcome, a note and an optional next date. Corrections
keep the earlier version and a reason. A review leaves the specimens unchanged. A decision
to dispose of material still needs a separate disposal request for each specimen.

## Disposal

Disposal is a request, a decision by a different person, and a recorded act, each its own event.

1. **Request.** Any operating role requests disposal of a specimen, with a method, a destination
   and a reason. An optional reason category keeps its label as recorded even if the catalogue
   changes. A specimen with an active disposal or all-use hold (a use hold does not count), a
   specimen already carrying an open request, or one outside the repository cannot be requested. The request is an immutable snapshot of the specimen's revision and location state.
2. **Decision.** A second person with an operating role and the explicit approval permission
   approves or rejects with a reason. Admin or superuser status does not substitute.
   Disposal and all-use holds block approval and execution. A use-only hold allows both.
   The requester, or a manager, can cancel a request that has no decision yet. Rejection and
   cancellation end it; an approved request is not cancelled but recorded or left out of date.
3. **Out-of-date request or approval.** A request or approval is valid only while the specimen is
   unchanged. Any change after it (a relocation, a hold, an amount change, a correction) makes it
   out of date; it can no longer be approved or recorded, the old record stays visible and a new
   request is needed.
4. **Record disposal.** An operating role records that the material was disposed of. This frees the
   position, closes out the amount, ends any open check-out and sets the status to disposed, using
   the approved method and destination. Approval is permission, not evidence that destruction
   happened; the recorded act is.

The specimen record, its history and its position history remain. A disposed specimen cannot be
returned, moved or used again; only an annotation can be added.

In **Disposal requests**, all four staff roles can use **Export CSV** to download up to 10,000
matching requests across pages in the selected order. The file includes the request time in
UTC, current state, specimen ID, method, destination, reason category, requester and decision
maker. Filter by reason category to export one group of requests. The personal filters use
the signed-in account. The export records the account, filters, sort and
number of rows in the audit trail.

## Corrections

A correction adds a record with its reason and leaves the original in place. Admin and manager may:

| Correct | Rule |
| --- | --- |
| A specimen's type, container, participant, collection or collection and processing times | Needs a reason. An aliquot or derivative takes participant, collection and collection time from its parent, so those are corrected on the parent. Type, participant, collection and times cannot be corrected once a specimen has children (the lineage needs the owner's review). After disposal a correction is kept as an annotation only |
| A custody event | Destination and custodians only. Times, kinds, links and locations are never rewritten; a time or location mistake needs a new event |
| A thaw record | A new record replaces the latest version; the count is recomputed |
| A recorded movement (specimen or container) | A new compensating move linked to the wrong one |
| An amount | A signed adjustment, or a reversal of a consume or adjust entry |

## Bulk import

**Participant codes.** In **Participant files**, an administrator or manager can validate a
CSV headed `participant_code`. A code already in the catalogue appears as present. Invalid or
repeated codes need correction before the file can be committed. A single commit adds all new
codes and links the rows to their catalogue entries. The specimen import requires existing codes.

**Specimens.** An operating role uploads a CSV with the required columns
(`row_key`, specimen type, container type, amount, unit, collected, processing start and
completion, participant code, collection code, box code, position label and prior thaws).
Unknown columns are errors. **Validation** stores the rows as read, the total number of
errors and details of the first 200 errors. It creates no specimen or ID and reserves no
position. The limits are 1,000 rows and 2 MiB. For a repeat upload, the warning shows
when specimens from those contents were last registered, even if someone validated the file again
afterward. If it has only been validated, the warning gives the latest validation time.
**Commit** revalidates every row
against the current catalogues and positions and registers and places all rows in one transaction,
or none. A validated batch expires after 24 hours and commits at most once; committing again returns
the first result. Only existing coded participants, collections, types and units are accepted. The
placement time is the commit time and the collection and processing times are as supplied.

Optional `identifier_CODE` columns use the exact code of an active identifier kind. The
specimen import template includes these columns. Values keep their case and punctuation.
Use the row and column named in the validation result to correct the file.

Optional `field_CODE` columns use the exact code of an active specimen field. For example,
enter `LOW` in `field_FILL` for the demonstration’s low fill level. Use **Column guide** for
options, units and precision. Leave inherited fields blank on aliquot rows. Derivatives
inherit none. Check **Specimen fields** under **Rows as read** before committing. On **Specimens**,
use **More filters** to find current values and **Columns** to show them. **Export CSV**
includes every field in code order, even if retired or hidden.

The original thirteen import headers remain valid. Add any of `collection_method`,
`additive` and `processing_method` for catalogue codes, `procedure_reference` for a reference
up to 160 characters and `visit_label` for a label up to 40. If a code changes, is reassigned
or becomes inactive before registration, check the file against the catalogue and upload
it again. The Specimens register filters by method, additive and whole visit label, ignoring
case for the visit. Its CSV includes the five details regardless of the columns shown.

**Study visits.** On a study, managers can add a visit and enter the number of primary
specimens expected by type. Open a visit code and clear **Active** to retire it. Neither an
edit nor retirement changes a specimen’s recorded label. Counts describe the plan only.

On **Register specimen**, choose the collection first, then its **Study visit** if known.
In a CSV, use `visit_code` with `collection_code`, for example `M6` with `DEMO` in a fresh
demonstration. Check **Column guide** for active codes. Leave `visit_label` blank unless
the collection has no active visits. A planned visit fills the label from its name.
Leave both visit fields blank for child rows. If the visit or governing study changes
before commit, check the file and validate it again. A manager can correct an individual
specimen’s visit with a reason.

To find specimens linked to a planned visit across studies, open **More filters** on
**Specimens**. Choose **Has study visit** under **Visit link** and select **Apply**.
This includes retired visits and excludes specimens with only a typed label. Add
**Visit label** to compare records labelled Month 6 across studies. To search one
study, choose **Visits in study**. You can narrow it to a **Study visit** in that study.

To review labels recorded before a study defined its visits, choose **Visit label only**
under **Visit link**. Leave **Visits in study** and **Study visit** unset. This finds
specimens with a label and no link, including aliquots that inherited a label.
Add **Visit label** to check one spelling, such as Month 6.

To find specimens with neither a link nor a label, choose **No visit information**
under **Visit link**. Clear **Visits in study**, **Study visit** and **Visit label**.
Choose **Primary specimens** under **Lineage** to exclude aliquots and derivatives.

In the **Specimens** export, read `visit_study_code` and `visit_code` together to identify
the visit. They follow the specimen’s link even if the visit is retired or the collection
changes studies. Both are blank for an unlinked specimen, even if its `visit_label` matches
a planned visit.

On **Studies**, open a study and choose **Visits**. In a fresh demonstration, filter
**DEMO-STUDY** to **Month 6 (M6)** and **Incomplete**. Participant P-000123 has both expected
plasma specimens and no buffy coat. Select **2/2 Plasma** to check the primary specimens in
**Specimens**, or **Export CSV** on Visits to download the filtered table. Counts include
specimens that have since left storage. They say nothing about consent or availability.

To check one participant’s specimen IDs, select the **Primary specimens** count beside
their code, even if it is zero. **Specimens** lists all types for that participant at
the visits shown, including retired visits and types outside the current plan.
Select **Export CSV** there to download the IDs.

**Visits with primary specimens** shows how many of the displayed visits account for
that participant’s total. Three specimens at Baseline count as one visit. One each at
Baseline, Month 3 and Month 6 count as three visits. Select the heading to see the
fewest visits first and select it again for the most visits first. Ties stay in
ascending participant code order. The Visits CSV follows the same order across all
pages, keeps the counts by visit and type and omits both participant totals.

To check specimen IDs across all participants, choose one visit or **All visits** and
select **Apply**. Above the table, select **Primary specimens with a participant**.
The total includes types outside the current plan and stays the same when you search
by participant or filter by completeness. It appears only when there are specimens
to show. Choose **Export CSV** in **Specimens** to download their IDs.

If a participant’s count looks low, check for primary specimens missing a link.
Neither group increases the number of specimens received for a participant in the
Visits report or its CSV.

| Find | How to check |
|---|---|
| Specimens missing a participant | On **Visits**, select **Primary specimens without a participant** above the table. This count appears when the selected visit or study has any such specimens, even if no participants match the filters. |
| Specimens missing a visit link | In **Specimens**, open **More filters** and set **Lineage** to **Primary specimens**. Leave **Visits in study** at **Any study** and **Study visit** at **Any study visit**. Choose **No study visit** under **Visit link** and select **Apply**. This includes blank and typed labels and excludes links to retired visits. Add **Visit label** to find a particular typed label, such as Month 6. |

You can save either search in **Specimens** or export its results.

To find everyone missing some or all expected specimens, choose **Incomplete or none**
under **Completeness** and select **Apply**. With **All visits**, the table and CSV show
each participant once, even if several visits match.

Choose **No primary specimens** under **Completeness** and select **Apply** to list
and export participants with zero primary specimens across the visits shown.
With **All visits**, one primary specimen at any visit excludes a participant,
even if the type falls outside the current plan and the visit shows **None**.

To compare specimens over time, leave **All visits** selected, choose **Primary specimens
at every visit** under **Completeness** and select **Apply**. The report and CSV include
participants with at least one primary specimen of any type at each visit shown, including
retired visits. Three specimens at Baseline cannot make up for an empty Month 6.

To find participants who met the expected counts for every specimen type at every visit,
leave **All visits** selected and choose **All displayed visits complete**. **Complete**
matches at least one visit. If you select a single visit, both filters give the same results.

Choose **Above expected** under **Completeness** to find participants with more primary
specimens of an expected type than planned at any displayed visit. For example, a visit
showing **3/2 Plasma** and **0/1 Serum** matches the filter and still shows **Incomplete**.
The table and CSV list each participant once.

If a manager removes plasma from the visit plan, the report and CSV still show registered
plasma under **Outside current plan**. Select the count to see the primary specimens.
Only types in the current plan affect completeness and **Above expected**. A visit with
plasma but no expected specimens received still shows **None**.

Choose **Outside current plan** under **Completeness** and select **Apply** to find
participants with these counts. With **All visits**, the report and CSV list each
participant once, even if several visits match. Each visit uses its own current plan.

To check all three kinds of differences together, choose **Any difference from plan**
under **Completeness** and select **Apply**. The report and CSV list each participant
once, even if one visit has extra plasma and another has no specimens. A **Complete**
visit can still match if it has extra specimens or types outside its current plan.

To list and export participants whose counts match the plan exactly, choose **Exact
match to plan** under **Completeness** and select **Apply**. Every visit shown must
match its current plan for each primary specimen type. If a visit calls for just two
plasma specimens, a third plasma specimen or a serum specimen rules out a match.

**Existing inventory.** Add `parent_row_key` and `derivation` to link an aliquot or derivative
to a parent in the same file. Use the parent’s exact row key and `aliquot` or `derivative`. See
the **Column guide** in **Upload CSV** for the fields children inherit. Give the amount each
container holds now. Registration adds the lineage without taking an amount from the parent.
Use **Inventory totals** or **Download totals CSV** to compare the validated counts and exact
amounts with the earlier inventory. A family is a primary with at least one child in the file.
While the import is **Ready to commit**, use **Rows as read → Download rows CSV** to check each
parent link, exact amount and position against the source inventory. Compare the files outside
the application. Each download records the staff member, import and row count.

The quantity field accepts up to 80 characters after trimming surrounding whitespace. Registration
keeps that text alongside the numeric amount and unit in the initial quantity entry. If an older
pending validation reached the 80-character cutoff, upload the original file for a fresh check.

In **Imports**, administrators, managers and technicians can export the six summary columns for
up to 10,000 matching validations across pages. The download uses the applied file-name search
and sort order. Open an individual import to inspect its specimen rows and validation messages.
Use **File line** to find the start of a row in the original text file. A quoted field can
span several lines. Inside a quoted field, write a literal double quote as two double quotes.
If a quoted field is unfinished or has extra text after its closing quote, validation reports
the starting line of that record. Correct the file and upload it again. Earlier validations show
**CSV record**, which counts a multiline row once. Both counts start at 1 for the header and
include blank records. After a commit, use the row key and source reference in **Registered
specimens** to find the assigned ID. Select **Download receipt CSV** there to save those matches
in file order. The receipt stays the same after specimens move, and each download records the
staff member, import and row count. Select an ID to open the specimen record, or print labels
in registration order. Imports with more than 200 specimens show a link for each range, with
up to 200 labels per PDF.

## Labels, lookup and exports

In either label preview, select the **Code 128** (linear bars) or **Data Matrix** (square symbol)
tab above the labels. The PDF uses that choice. The default is Code 128. Set the environment variable
`LABEL_SYMBOLOGY=datamatrix` to preselect Data Matrix. Print at actual size. The default stock
is 50.8 × 25.4 mm, a working assumption. The Django setting `SPECIMEN_LABEL_STOCK` overrides it.
The project has tested Data Matrix PDFs with a software decoder. Qualify printed labels with
your stock, printer and scanner before use.

**Specimen labels** print one specimen ID per PDF page, in text and as the selected symbol.
All staff roles can print up to 200 from a specimen record or the register. Operating roles
can also print from a committed import.

**Location labels** print one location code per PDF page, in text and as the selected symbol.
All staff roles can print up to 200 locations of one kind at a time. The location may be a unit,
rack, shelf or box.

Each download records the codes, count, stock, template version and symbol. Label codes must
have 1 to 32 printable ASCII characters. If any label fails the fit check, the preview names the
code and blocks the whole download. Try the other symbol or ask your administrator about the
stock.

**Lookup.** The top bar trims surrounding spaces and first checks the specimen ID regardless
of case. It then checks current identifiers for an exact match, including case. A single match
opens the specimen. Several matches open the filtered Specimens register.
If no specimen matches, the top bar checks location codes. A box opens at its grid. If several
kinds of location share a code, choose the record from the matches.

**Lists and exports.** Specimen and storage lists search, filter, sort and paginate on the server.
The specimen, unit, rack, box, position, site and room lists and the catalogues export to CSV with
the filters on screen. Exports over 10,000 rows are refused rather than truncated, cells that could
be read as formulas are escaped, quantities are exact decimals, and each export is audited with the
selection and row count.

**Saved searches.** On **Specimens**, choose Available under Status, Plasma under Specimen
type and a freezer under **More filters** → **Storage unit**. Select **Apply**, sort the results
and choose **Save search**. Give it a name. Only you can see it unless you choose **Share with
all staff**, which also shares the filter values. Each person opens it from **Saved searches**
to see or export current matches with their own access. Dates and event cutoffs stay fixed.

To change the filters, apply the new ones first. Choose **Edit** beside the search and select
the option to replace its filters and sort. You can also rename, stop sharing or remove the
search. Administrators can manage shared searches. If a saved choice has been retired, correct
or clear the filter before running it again. Manual searches can still find historical entries.

## Equipment

Equipment records describe the vessels and devices that hold or watch the specimens. Everything
here is a record of what the repository entered; OpenBGA Biorepository sets no limit, interval or level of
its own, and it neither monitors temperature nor raises alarms.

**Register.** Admin and manager register equipment with an asset ID, a kind (LN2 tank, freezer,
monitor, supply dewar or other), make and serial number, whether it is critical and, for a tank or
freezer, the storage unit it is the enclosure of (at most one active piece of equipment per unit).
The repository enters the temperature limits, the LN2 level unit and the low level it wants compared
against; none is defaulted. The kind and asset ID are fixed once entries exist. A status change
(in service, out of service, retired) carries the time it took effect and a reason and is
append-only. Out-of-service equipment still accepts entries; retired equipment accepts only
corrections.

**Service events.** Maintenance, calibration, repair, mapping and qualification are recorded with
the outcome, who did the work (staff or an outside provider), the reference device where one was
used, the findings as found and as left, an attachment and the next due date, which the repository
types. The due list shows the latest event per equipment and kind against that date, as overdue or
coming up; the dashboard counts both. A date is a date the repository entered, not a schedule the
product imposes. Select Last performed to open the event behind a due date. The equipment record
shows the full service log in pages of 50, newest performed date first. A correction or
withdrawal links back to its original entry, including when the two appear on different pages.

**LN2 log.** A level check records one level; a fill records the level before and after, the amount
added, the supply dewar and the delivery reference. Levels and amounts are exact decimals with
units. The change since the previous entry is derived when shown, not stored, and a vessel whose
latest level is below the low level the repository set is flagged.

**Temperature readings.** Readings are entered one by one or imported from a CSV (checked first,
then committed with a reason; a checked file expires after 24 hours). At commit, each row’s
equipment must still accept readings and any named device must still be a temperature monitor.
If either asset is retired, the whole file stays uncommitted. Check the asset IDs on the indicated
row against the register. After a register correction, you can retry the same file until its
check expires. Upload a new copy if the CSV needs correction. A reading at the same time and
probe position as an existing one for the equipment is refused. Each reading keeps the limits in
force when it was recorded. The register and CSV distinguish readings within those bounds from
readings with neither bound, even after the equipment limits change. A reading outside
those limits that no excursion covers is listed on the dashboard until an excursion is opened for it
or the reading is corrected. On the Imports tab, staff can download a CSV with one row per
matching file validation, including its state and the row and error counts. Open a committed file
and select **Readings from this file** to review or export its current readings. **Readings as read**
shows the rows saved at validation. On these pages and on equipment and excursion records, the
measurement time includes seconds, any fractional seconds and the repository’s UTC offset at that
instant. **Record reading** and **Correct reading** accept up to six fractional digits. Include
the source UTC offset when the local hour repeats. To correct only a note or another detail,
leave **Read at** as shown. In a readings export, **Measured at** gives local time to the second and **Measured at
(UTC)** gives the exact instant, including fractional seconds. Each logger CSV column needs a name that is unique after
ignoring case and surrounding spaces. Every nonblank record needs one cell per heading. If a row
has too few or too many cells, the check identifies its row number and blocks the entire import.
A probe position can contain up to 80 characters and a note up to 4,000. Surrounding spaces do
not count. If a value exceeds its limit, correct the indicated cell and upload the file again.

**Excursions.** A technician, manager or admin opens an excursion on a piece of equipment and fills
in what is known: period, extreme reached, how it was detected, cause, action taken and impact
assessment. The life is *open*, *awaiting review* and *closed*: a technician submits it once it has
an end, a cause, an action and an impact assessment, and a manager or admin **other than the person
who submitted it** returns it with a note or closes it. A closed excursion can be reopened by a
manager or admin with a reason. The second-person close is a default, not a sourced rule. While an excursion is open the specimens that were in the unit during it are
computed from storage's recorded movements (placements, check-outs and check-ins, disposals, box
and rack moves); closing captures that list with the closing entry, and it stays fixed. OpenBGA Biorepository
records the review; it does not decide specimen quality. Operators can explicitly select affected
specimens and place disposal, use or all-use holds with a reason, in batches of up to 200. The
excursion and specimen state are rechecked before the whole batch and its history are saved
together. Each hold keeps the excursion number in its reason and remains an ordinary manual hold
that a manager releases from the specimen record. Existing holds remain separate; closing or
reopening an excursion does not place or release any hold automatically.

**Corrections.** Log entries, readings and service events can be back-dated (paper logs and logger
downloads), but not into the future. A correction replaces or withdraws an entry with a reason and
keeps the original and every earlier version. Managers and admins correct any entry; others only
entries they recorded. Eight equipment history tables are append-only in the database, and
equipment and excursions cannot be deleted. Attachments (up to 10 MiB, the type confirmed by content,
checksummed) are always downloaded, never displayed inline.

## Incoming shipments

An operating role records the receipt and links specimens when registering them or committing
an import. Verification applies to the current receipt. Each discrepancy needs a resolution
with a reason. A shipment can close only after verification and resolution of all discrepancies.
The verification report is available for a closed shipment.

A manager or administrator corrects a receipt by adding a version with a reason. Changing the
sender, sender’s reference or a count, adding a file, or moving the receipt time past the
verification requires a new verification and reopens a closed shipment. Other corrections
carry the verification forward. Earlier versions and the verification history remain visible.

## Distribution

Distribution records how material leaves the repository for another institution: what the
repository's own records say about consent, who asked, who decided, what was sent and what came
back. It records what people declared and did and refuses steps those records do not support. It
does not decide consent, judge a request's scientific merit, approve on a committee's behalf,
classify a shipment or claim compliance with any rule; every refusal quotes the recorded fact
behind it. Everyone who works with it is staff: requesters do not sign in. The investigators and
contacts it holds are professional contacts, and a participant is still only a coded identifier;
no consent form, signature or scan is stored.

**Studies and collections.** A manager defines a study (code, title, status, and its consent basis)
and links the collections it governs; a collection belongs to at most one study at a time. The basis
is chosen per study: **records** means each participant's consent record is looked up, and
**determination** means a recorded study-level determination (a reference the repository types)
covers the collection, so a participant's refusal still blocks but a missing record does not.
Material with no participant, no collection or a collection no study governs cannot be requested,
allocated or sent, except that a determination study can cover material without a participant.
Ending a link and linking the collection to another study does not lift what was recorded under
the earlier one: a participant's refusal or withdrawal under any study that has governed the
collection keeps blocking that participant's specimens in it.

**Consent records.** A manager records, per participant and study, the form, the decision
(consented or refused), the answer for each scope category the form asks (permitted or refused),
the date, who signed, how it was documented, a source reference, any restrictions (shown to
reviewers and pickers, never parsed) and an optional expiry. Categories, forms and their versions
are the repository's own data; a category the form does not ask is "not addressed" and permits
nothing. The current record governs all of a participant's material in the study, including
material collected under an earlier form. A change of scope is a new record; a mistake is corrected
with a reasoned correction that keeps the original.

**Participant files.** A manager or administrator can validate coded participants and first
consent decisions in separate CSV files. A participant code already present needs no new entry.
An existing consent for the participant and study blocks the entire consent file. Changes,
corrections and withdrawals each need their own record. A file can be committed once within
24 hours, with one reason for the whole file. The file register links the row to the decision
and managers can follow the decision back to the source row.

**Withdrawal.** A manager records a withdrawal as no further contact, no further use or destroy,
with the date it takes effect and how it was received. No further use and destroy place a use hold,
referencing the participant and study, on each available or exhausted specimen of that participant
in every collection the study governs or has governed, release any allocation of those specimens and leave picked ones for
staff to put back, all in one transaction; specimens already distributed are listed on the consent
page with their shipment and the agreement's end-of-use and onward-transfer terms, and staff record
the follow-up they did. For destroy, the page offers to file ordinary disposal requests for the
held specimens; another person still approves each. Nothing is disposed, anonymized or deleted by
the withdrawal, and the software contacts nobody. Holds are placed and released at the time of
recording; the withdrawal keeps the date reported. A manager can escalate an active no-further-use
withdrawal to destruction with a received time, effective date, channel and reason. The new
instruction is retained separately, and the original withdrawal, holds and follow-up links stay
intact. Escalation does not place additional holds or file disposal requests; those remain explicit
actions. The received time and effective date cannot precede the original instruction or be in
the future. A duplicate escalation, a reinstated withdrawal or a no-contact-only withdrawal is
ineligible.

Reinstatement releases the withdrawal's holds and requires another manager than either the
original withdrawal recorder or the escalation recorder. It names the current consent record made
after the withdrawal whenever there is one, and that record's recorder cannot reinstate either.
After escalation a named record must have been recorded after the escalation; an intervening
consent record needs a fresh record or correction. "Recorded in error" is available only while no
record was made after the original withdrawal, and the status then returns to the last record
before it. Specimens
registered after a withdrawal are not held automatically; the consent page lists them and a manager
holds them.

**Requests.** An operating role creates a request for an investigator at an institution, with the
purpose, an ethics reference, how it was received, the use categories it needs and its lines
(specimen type, a count and optionally a study), then submits it. Each submission is kept. A person
with the request decision permission, who neither created nor submitted it, approves, rejects or
returns it. A manager can reopen an approved request that has nothing picked or packed (it must be
approved again), cancel one that has nothing picked or shipped, and close one with nothing left to
pick or send. A rejected request releases what it had allocated (this arises after a reopened
request is resubmitted and rejected). A manager links the agreement the request is sent under.

**Agreements.** A manager records an agreement (an MTA or DUA) with its institution, data level,
permitted use, categories, end-of-use and onward-transfer terms and reporting date, attaches the
documents (PDF, image, text or CSV up to 10 MiB each, always downloaded, never displayed inline), executes it with its dates and
may terminate it. One agreement can cover many requests; a request links one. An agreement is valid
from its effective date through its expiry date, unless terminated earlier. It is no longer
valid on its termination date. The reporting queue includes near expiries and reports due soon
or already due. Recording a report can set or clear the next date. Corrections keep earlier
versions and leave the current schedule unchanged.

**End of use.** An operating role records a recipient’s answer for up to 200 items of one
dispatched shipment. Each item keeps the evidence and any reasoned corrections. A return counts
when recorded. A recipient’s confirmation of destruction on a withdrawal counts for the
participant’s items in that shipment only if their collection was linked to the study by
the time staff recorded the confirmation. Former links count. A later first link does not.
These sources stay on their original records. End-of-use reports leave custody and specimen
status unchanged. Managers can open the shipments awaiting an answer under each expired or
terminated agreement.

**The gate.** One check decides whether a specimen can be allocated, picked, packed and dispatched:
the specimen is available and carries no use or all-use hold (a disposal hold, including the
allocation's own, does not block); it is not allocated to another request; its collection is
governed by an active study; the request is approved and names that study if it names any; the
consent basis is satisfied (a refusal and a withdrawal always block, including one recorded under a
study that governed the collection before a relink; under records there must be a
record, whose current version must permit every use category the request names and must not have
expired; under determination the participant's current record, if any, must not refuse those categories). Dispatch also needs
a valid agreement for the request's institution, categories within its permitted ones, a data
level that allows participant codes if they are included, and the specimen unchanged since
packing. Packing and dispatch also need the specimen still checked out from its pick. At dispatch
the agreement's validity and consent expiry are judged on both the day the dispatch is recorded and
the date entered, so an earlier dispatch time cannot pass an agreement or consent that has since
ended. Restrictions text, remaining stock, collection and processing details and the minimum
quantity inform the choice without affecting eligibility. A manager can correct a wrong record
with a reason. The gate runs again on the next attempt.

**Allocation and picking.** A manager allocates whole specimens to a request line, up to 200 at a
time and never beyond the line's count; an allocation reserves the specimen, not its position, and
places a disposal hold that is released with the allocation. Allocated specimens can still be moved
or used by others; the pick list shows it. The pick list is a PDF printout sorted by location
(site, room, unit, rack, box, position) with restrictions and blockers; printing is audited and it is
not a record. To send part of a specimen, derive an aliquot first and allocate that. Picking is an
ordinary check-out to the person picking, destination the request; a line can be marked not found,
and nothing moves. Putting a picked specimen back is an ordinary check-in; one that was checked in
from the specimen record after the pick is recorded as put back without a second check-in (packing
and dispatch refuse it until then). Times entered cannot precede the previous step: allocation not
before the approval, picking not before the allocation, packing not before the last pick, dispatch
not before packing.

**Shipments.** An operating role creates a shipment for an approved request and chooses its contents
from the picked allocations. Packing records what the shipper declares: temperature class,
refrigerant and dry-ice weight, a classification and note, package count, emergency contact, logger
IDs, storage instructions, whether participant codes are shown on the manifest (refused at packing
unless the agreement's data level is coded or limited) and whether the packer confirms training. The software records these as declared and never classifies a shipment or
blocks on the shipping declarations. A second person who checked the package is optional and must differ from the packer.
Unpacking returns the shipment to draft. A notification (shipping notice, tracking) is a recorded
act; nothing is emailed. Dispatch records the courier, tracking number and who it was handed to,
rechecks every specimen and the agreement, then freezes the contents as one record per specimen
(accession, type, container, quantity and unit, study, and the participant code only if the
manifest includes it) and dispatches each specimen. The manifest is a PDF: before dispatch it shows
the shipment as it stands and is marked "Not dispatched"; afterwards it is built only from the frozen
records and the shipment's fields, so later corrections never change what was sent. Collection dates
are not on it, and participant codes are off unless chosen and the agreement's data level allows
them; before dispatch they print only while the request's current agreement allows them. A manager can cancel a draft or packed shipment.

**Receipt.** The recipient's verification is transcribed: who received and unpacked, when, the
condition (including lost), refrigerant on arrival, a temperature note, discrepancies, an
exception for each affected item and an attachment. A manager corrects a receipt by a new version
that keeps the earlier ones. Receipt changes no specimen; dispatched material is outside custody.

**Returns.** A specimen returns only from its shipment. Staff record the quantity returned, the
condition, the thaws the recipient reported (or that they are unknown) and who received it. The
specimen becomes available (or exhausted if nothing came back), goes into the receiving person's
hands as an open period, and carries a use hold referencing the shipment, so it cannot be used or
sent again. Storing it is an ordinary check-in. A manager reviews the return and either releases
the hold or keeps it with a reason; disposal remains the ordinary approved request.

**History.** Requests, shipments, consent records, withdrawals, agreements and returns each show a
timeline built from append-only tables, with notes; the specimen's history shows the allocation,
dispatch, return and holds with their references. Pick lists, manifests and CSV downloads are
audited. On a study, consent, agreement, request or shipment, open History to see who recorded
each change and when. Use Next page for older entries. Each page shows up to 50 changes in
chronological order. Admin and manager can also select **Change history** while editing a scope
category, consent form version, institution or investigator. Requests, allocation, shipments,
consent and returns take the same single lock as storage and specimens; catalogue saves do not.

## Location checks and quality control

A location check freezes a random selection of up to 200 stored specimens and their expected
locations. Staff explain each discrepancy. Completion checks for intervening movements,
including moves of a containing rack or box. The check leaves inventory unchanged.

Managers and administrators define quality control tests. Operating staff record a numeric
result or one of the listed values. Managers and administrators can correct or withdraw
a result with a reason. The original unit or listed value stays with its version. Results
belong to the individual specimen. Allocation shows the latest result for information and
does not change eligibility based on it. All staff roles can filter and export the register.

## Inventory audits

To review audits across boxes, open Inventory audits, apply a search or status filter, choose
the sort order and select **Export CSV**. The file gives the frozen box code, status, creation
time, creator and full reason for each audit number. Open that number in the register to see the
position snapshot and any observations or discrepancies.

Inventory audits compare a box with a saved expected inventory. Operators record every position
as empty or with the code they observe. Completion checks specimen IDs first, then exact current
identifiers of unique kinds that identify one specimen. The completed audit retains each code and
any specimen ID it matched. Discrepancies require an explanation. A completed audit is evidence of the check, not a change to
stock: use the ordinary custody workflows to investigate and correct a location separately.

Working defaults are one active box of at most 400 positions, all observations submitted together,
and completion or cancellation by any operating role. Viewers read the records. Expected contents
and final results are append-only; repeat an audit to correct it, retaining the earlier record.
Relevant storage changes after the snapshot prevent completion; cancel and start again against
the current inventory. Operators can enter observations manually or load a normalized scanner CSV
for one box, review and adjust the grid, then complete the audit. Loading a file does not save
results or a draft. The source file is not retained; the completed audit keeps the reviewed
observations. The project format and bounds are working defaults in [product scope](product.md);
device-specific exports need conversion. In-app help describes the fields, controls and errors.

## Deviations

For a review meeting, open Deviations, apply a search or status filter, choose the sort order
and select **Export CSV**. The download includes the six register columns across all matching
pages. Open a report by its DEV number to read the investigation and review history.

Staff record departures from a procedure or expected practice, with the observed time,
description, immediate action and optional links to an excursion or inventory audit. Investigation,
corrective action and effectiveness evidence can be added while open. When action is unnecessary
or a cause cannot be established, explain the assessment rather than leaving its field empty.

Working default: an operator submits a complete report for review; a manager other than its
creator and latest submitter returns it for more work or closes it with a reason. A manager can
reopen a closed report. These roles and the review sequence are product choices, not a claim of
independent quality qualification. The repository decides what evidence is adequate.

Each save keeps its reason, actor, server time and prior values. Concurrent changes require the
operator to reload and review the latest version. Closed reports and earlier events remain on
record. This text-only register does not place or release holds, decide specimen suitability,
assign training, send notifications or impose deadlines. In-app help covers its fields and actions.

## Training

Managers and administrators assign a training topic to an active staff account, with an optional
procedure/version reference and deadline. They record the completion date, trainer or provider
and evidence, and may add a competency assessment and renewal date. All staff can read the
register, filter dates that need attention and export the matching register rows to CSV. The repository decides what training and evidence
are adequate; no interval or curriculum is supplied.

Working default: this is manager-maintained recordkeeping, including a manager's own training,
not a separate approval or electronic signature. Corrections and cancellation keep their reason,
actor, time and earlier values. Renewal is a new assignment. Records do not certify competence,
change permissions, block specimen work or send notifications. In-app help describes the fields,
date filters and state transitions.

## Limits to know

| Limit | Detail |
| --- | --- |
| Roles, disposal authority and request decisions | Defaults (product scope); each repository decides who holds them |
| No thresholds | No limit on time out of storage, time away, thaw count or hold age; none is flagged. Temperature limits, low levels and due dates exist only where the repository typed them |
| Consent is what the repository records | The software compares requests with the records it was given; it does not decide consent, read consent forms or contact participants, and it has no override of a blocked step |
| No requester accounts | Staff enter and decide requests. Only staff can receive daily summaries |
| Distribution declarations | Shipping classification, refrigerant and training are recorded as the shipper declares them; nothing classifies a shipment or blocks on them. The manifest's fields are working defaults |
| No recall | A withdrawal lists material already distributed and records follow-up; it recalls nothing |
| Allocation reserves the specimen, not its position | Others can still move or use allocated material; a disposal hold stops only its disposal. Allocation is whole-container |
| Time away is not time out of storage | A long wait between picking and dispatch does count as time out of storage |
| No monitoring or alarms | Readings are entered or imported; nothing is polled, and no notification is sent |
| Box audit import | Normalized scanner CSV for one box at a time; no device-specific import or hardware qualification |
| Quality workflows | Deviation investigation and review are recorded as staff assess them; no automatic quality decision. Training records do not establish qualification or grant access. Excursion holds require explicit operator selection; temperatures and reviews never place holds automatically |
| One repository organization | No tenant layer; permissions are not site-scoped |
| Storage writes are serialized | One lock per storage-changing operation; fine for one repository's pace |
| Disposal approvals are brittle by design | Any change to the specimen after approval needs a new request |
| Stacked holds | The same scope can be placed twice; each needs its own release |
| Browser selection of boxes | Action forms list every active box; very large repositories would want search |
| Label output | Code 128 or Data Matrix; stock size is a default |
| No compliance claim | The audit trail is built to support a quality system; it is not a conformance statement |

## Electronic record retention

Staff can read **Record retention** at `/repository/record-retention/`. It starts as **Not
recorded**. A deployment administrator with the `admin` role who is also a superuser records or
clears the repository's statement under **Administration → Core → Repositories**, with a required
reason and stale-edit protection. History opens on the latest 20 changes. Staff can page back to earlier changes and
open **Statement wording** to read the text before and after each change, including a cleared statement. No duration or
automatic deletion is inferred, and the statement is the repository's own text, not a compliance
claim.

## Announcements

The `admin` role posts announcements under **Setup → Announcements**. Each has a title, a
plain-text message, an importance (Notice or Important) and one or both places: the sign-in page
and the staff dashboard. No other page shows them. Who sees one follows the account, not the
page: a visitor who is not signed in sees only sign-in page announcements, and signed-in staff
only staff ones. Anything on the sign-in page is public, so keep confidential and participant
information out of it. Messages are shown exactly as typed; formatting, links and HTML are not
interpreted.

An announcement shows from **Show from** until **Show until**, or until it is withdrawn when no
end is set. Withdrawing is permanent: the announcement stays in the list with its history and
cannot be changed or shown again. Announcements are never deleted, there is no draft or approval
step, readers cannot dismiss them, and nothing is emailed. Posting, every change and withdrawal
are audited with the administrator and the values before and after.

## Demonstration accounts and reset

`seed_demo` creates the organization "Example Biorepository", the accounts `demo_admin`,
`demo_manager`, `demo_technician` and `demo_viewer`, a small storage structure, one short specimen
journey, the equipment records of its tank and freezer (level log, readings, two excursions) and a
first distribution journey (a study with a consent record, an executed agreement, one request sent,
received and partly returned, one waiting for a decision), all synthetic. `demo_manager` also holds
the disposal approval and request decision permissions so both approval flows can be shown. A
visitor can try a request with two accounts: the technician creates and submits one, and the
manager, who did not, decides it; the technician is refused. `seed_demo --full` adds a working repository: about 350 specimens from 70 coded
participants in seven storage units and some thirty boxes (from empty to full, with blocked
positions and one retired box), aliquot and derivative families, check-outs returned and check-outs
still out for hours to a month, observed thaws, disposal and all-use holds, disposal requests in every
state, bulk imports (two committed, one waiting, one with errors) and reasoned corrections. It
also gives every unit its equipment record with about three months of history: quarterly
maintenance, a mapping, an overdue calibration, a repair with out-of-service and back-in-service
changes, twelve weeks of LN2 level checks and fills, thirty days of imported temperature readings,
a closed excursion that captured the specimens in the unit, an open one, and one out-of-limit
reading left without an excursion. For distribution it adds studies governing the cohorts (one by
consent records, one by a study-level determination, one collection left ungoverned), consent
records with a refusal and a withdrawal whose holds sit on that participant's specimens, a second
institution whose agreement ends within 60 days, and a request approved, picked and packed awaiting
dispatch. For quality it adds inventory audits (completed with and without a discrepancy,
cancelled and open), deviations (open, awaiting review, closed and returned for revision) and
training records (assigned, overdue, completed, renewal due, corrected and cancelled). The limits
and low levels in it are labelled demonstration values.
It uses only the services the application uses, and adds nothing when run again. Its events carry
times relative to the moment of seeding, except approvals, disposals and other steps the services
stamp with the current time.

`--announce-accounts` posts one sign-in page announcement that lists the manager, technician and
viewer accounts by role and their shared password, for a public demonstration; see the README. It
never lists `demo_admin` and refuses to publish a password that opens that account. The listed
accounts become shared demonstration accounts: whoever signs in to one cannot open its password,
email address, access token or two-factor pages, and no password-reset link is mailed for it. Nothing else sets
that restriction, and no page removes it.

`reset_demo` erases every record and seeds again, only on a deployment that opts in and holds the
demonstration repository or nothing; the public demonstration runs it daily with `--full`. See
[operations](operations.md).

## Tables and page help

Table search, filters, sorting and pagination run on the server. DataTables/ColReorder enhance
column visibility and order; column preferences stay in this browser. Vendor versions and licenses
are included under `static/vendor/datatables/`.

The documentation icon at the top right opens help for the current page or form in a resizable
right panel. It explains the page's purpose, actions, fields and workflow rules. The panel follows
navigation and remembers its width and open/closed state for each account in this browser.
Drag its left edge or focus the separator and use the arrow keys to resize; use its close button
or Escape from inside the panel to close it. Contributors use the
[`document-page` skill](../.agents/skills/document-page/SKILL.md) to update help with each page change.
