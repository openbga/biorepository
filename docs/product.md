# OpenBGA Biorepository: product scope

OpenBGA Biorepository is a free, open-source biorepository management system: where every specimen is, what
it is, who handled it and what happened to it, from registration through storage, custody,
disposal and distribution to another institution. This document says what the product must do,
why, and in what order. It does not prescribe architecture; [workflows](workflows.md) describes
what is built in detail. Domain claims cite public sources, listed under Evidence and limits so
they stay checkable after cloning. Researched 2026-11-12.

## Working assumptions

The product is built to the assumptions below. None is a rule of any standard; each is a choice a
repository should check against its own policy before it holds real records. Items marked
"expensive to change" shape the data model.

| Assumption | Consequence |
|---|---|
| One repository organization per deployment | No tenant layer. A site level exists in the storage tree; permissions are not site-scoped |
| Human specimens first; nothing in the model prevents animal or other material | Specimen types, containers and units are catalogues the repository manages, not code |
| No donor identifiers are stored. A participant is a coded ID with no name, contact, record number or birth date (expensive to change) | No identity tables. Free-text fields warn against identifying text. Re-identification, if any, happens outside the system |
| Collection and processing times are stored exactly, with time zone | Suits synthetic data and evaluation. Whether real dates must be coarsened or shifted is the repository's data-governance decision; changing precision is a schema change |
| Staff-only access | No requester or investigator accounts and no billing. Requests are entered and decided by staff; nothing is emailed |
| No regulatory claim | See "What this product claims". Electronic signatures are not implemented |
| Roles: administrator, repository manager, technician, viewer (expensive to change) | Admin implies the other three. Few sources describe biorepository roles, so the list is a starting point |
| Viewers have read-only access to operational records, including consent and agreement documents. They can export CSV and print labels. Catalogue entry history is available to administrators and managers | A repository that treats agreements as confidential would narrow this |
| Disposal approval is a permission granted per person (`accounts.approve_disposal`), held with an operating role; nobody approves their own request; no role, admin status or superuser status implies it | Second-person approval is checked on the server, under the specimen's lock |
| Request decisions are a permission granted per person (`accounts.approve_distribution`), held with an operating role; nobody decides a request they created or submitted | The decision records the committee's own reference and any conflict of interest it noted; the software does not judge merit |
| Thresholds belong to the repository | No limit on time out of storage, thaw count, hold age or time away. Temperature limits, LN2 low levels and service due dates exist only where the repository enters them |

### Defaults the workflows are built to

These defaults fill gaps the sources leave to the repository. They are visible in the
application's page help and in [workflows](workflows.md).

| Area | Default |
|---|---|
| Specimen identifier | `VP-000001` style from a database sequence; never reused, gaps are normal |
| Processing times | Optional. Processing cannot start before collection, cannot finish before it started, and a completion needs a start; no time may be in the future, and registration cannot precede collection or the completion of processing |
| Thaw history | Recorded when observed, never inferred from a check-out; a history unknown at registration stays marked unknown |
| Holds | Three scopes: disposal (blocks disposal only), use (blocks use and dispatch, not disposal) and all-use (blocks both) |
| Check-in | Into any free position; a checked-out specimen does not keep its slot reserved |
| Consent scope | Categories the repository defines as data (the demonstration uses general research, genetic research including whole genome sequencing, commercial use, and sharing outside the repository). Each consent record answers permitted or refused per category the form asks; a category the form does not ask permits nothing. Free-text restrictions are shown to reviewers and pickers, never parsed |
| Which consent governs | The participant's current record for the study governs all their material in it, including material collected under an earlier form |
| Consent basis per study | Either individual consent records, or a recorded study-level determination (for example a waiver) that covers material without a record. A recorded refusal or withdrawal blocks in both cases |
| Material without a consent basis | No participant, no collection, or a collection no study governs: cannot be requested, allocated or sent. There is no override; a wrong record is corrected with a reason |
| Who records consent and withdrawal | Administrator and repository manager |
| Withdrawal escalation | A manager can append a destruction instruction to an active no-further-use withdrawal without reinstating consent or releasing holds. Disposal still requires ordinary requests and separate approval; nothing is disposed of, recalled or contacted automatically. Whoever recorded the withdrawal, the escalation or the new consent cannot reinstate it; any new consent used for reinstatement must be recorded after the escalation |
| Withdrawal kinds | No further contact; no further use; no further use and destroy. The last two place a use hold on the participant's specimens in custody and release their allocations; destroy offers ordinary disposal requests, each approved by another person. Nothing is deleted or anonymized, and material already distributed is listed for recorded follow-up, not recalled |
| Agreements | Every shipment needs a valid executed agreement (MTA or DUA) with the request's institution. Valid from its effective date through the day before it expires or is terminated; dates are shown and nothing ends automatically |
| Allocation | Whole containers; send part of a specimen by deriving an aliquot first. Allocation reserves the specimen, not its position. Remaining stock is shown, not gated |
| Shipping declarations | Classification, refrigerant, dry-ice weight, emergency contact and the packer's training confirmation are recorded as the shipper declares them; nothing classifies a shipment or blocks on them. A second person at packing is optional and must differ from the packer |
| Manifest contents | Accession, type, container, quantity and unit, study, frozen at dispatch. Participant codes only when chosen for the shipment and the agreement's data level is coded or limited; collection dates never |
| Returns from a shipment | Accepted only from the original shipment; the specimen comes back under a use hold until a manager reviews it and releases or keeps the hold |
| Temperature reading assessment | Compare the exact reading with the lower and upper bounds saved with it. Equality is within the recorded limits. When only one bound exists, use that bound. When both are absent, show “No limits recorded” in the register, equipment record, excursion and CSV. Staff can filter readings by this assessment |
| Excursion review | A technician, manager or administrator opens and submits an excursion; a manager or administrator other than the person who submitted it closes or returns it |
| Holds from excursions | Operators explicitly select up to 200 affected specimens and a disposal, use or all-use hold, with a reason. The affected list is computed while open or awaiting review and frozen at closure. Holds keep the excursion reference in their reason and are released individually by a manager from the specimen record. Closing or reopening an excursion never places or releases holds automatically. This is a working product default |
| Inventory audits | One active box of at most 400 positions per audit. Operators submit all observations together; each position is explicitly empty or has an observed identifier. Unknown identifiers remain discrepancies. Completion requires an explanation for discrepancies and an unchanged storage snapshot. Audits never change inventory; corrections use a new audit linked to the previous one. These are working defaults, not repository policy |
| Scanner CSV observations | UTF-8 CSV (optional BOM), at most 128 KiB, with `box,position,state,accession` columns and exactly one row per snapshotted position. Each row names the same box and an exact position label; state is `empty` or `accession`. Load for review before completing the audit. No device-specific formats or scanner qualification are implied. The upload is not retained; only the reviewed final observations are saved. This interchange format is a working product default |
| Deviations | Operators report and update an open deviation, with optional excursion and inventory-audit links. Submission requires investigation, corrective action and effectiveness narratives; explain an unknown cause or why action is unnecessary. A manager other than the creator and latest submitter closes or returns the report with a reason; managers may reopen closed reports. Every change retains prior values and attribution. Text-only evidence, no automatic holds, suitability decisions, deadlines or notifications. These are working product defaults |
| Training | Managers and administrators assign training to active staff accounts and record completion, trainer/provider and evidence. Optional competency assessments and renewal dates are staff declarations. All staff read the register. Corrections and cancellation require a reason and retain earlier evidence; a new assignment records renewal. No fixed curriculum, renewal interval, qualification claim, independent approval or permission gate. These are working product defaults |
| Labels | Code 128, one specimen ID per label, nothing else printed. Stock 50.8 × 25.4 mm unless the deployment sets `SPECIMEN_LABEL_STOCK`; not yet read with a physical scanner |
| Operational bounds | 1,000 rows and 2 MiB per import, 200 labels per print, 10,000 rows per export, 1 to 50 children per split, 200 specimens per allocation, pick or shipment, 10 MiB per attachment. Product limits, not standards |

## What this product claims

OpenBGA Biorepository supports a repository's own records and quality system. It does not make a repository
compliant, accredited or certified, and it does not classify shipments, decide consent or judge a
request's merit. Do not write UI copy, README text or reports that claim compliance. Say
"supports" and name the record or control.

The audit trail records who, when, the old and new value and why, as 21 CFR 11.10(e) describes for
audit trails; no conformance with 21 CFR Part 11, HIPAA, CAP or ISO 20387 is claimed. Restricted
standards (ISO 20387, CAP checklists, IATA Dangerous Goods Regulations) are not reproduced here or
in code.

## The journey

The synthetic demonstration (`seed_demo --full`) walks the journey below. Staff can
create inventory audits for its seeded boxes.

```
storage unit (LN2 vapor-phase tank or freezer) -> racks -> boxes with a grid -> positions
-> specimen registered (type, container, amount, collection time, coded participant)
-> label printed -> stored in a position -> checked out (time out of storage runs)
-> split into aliquots, each stored -> parent checked in, observed thaw recorded
-> box moved to another rack -> specimen disposed with second-person approval
-> study, consent record -> request decided by a second person -> allocation, pick list
-> shipment packed and dispatched with a frozen manifest -> receipt recorded -> return reviewed
-> every step visible in custody history and the audit trail
```

Acceptance outcomes:

1. A manager defines storage: site, room, unit (with storage class, technology and nominal
   temperature), racks, towers, canisters or shelves, boxes, and positions from a container type
   with a grid and a numbering scheme. Creating or editing a unit accepts an exact nominal
   temperature from −273.15 through 9999.99 °C, with up to two decimal places.
   When adding a box, the manager can choose an active location with a free box slot.
   A rack or shelf can go at the top level of the unit or inside a location with a free node slot
   in the first three levels. Creating either record rechecks the slot before saving.
   A manager can save an active layout as a template and apply it to a new unit.
   Within the template size limits, all four levels, top-level slot numbers and box grid versions
   carry over. The manager can review and edit the unique code suffixes before saving.
   If the layout recipe repeats a key in the same JSON object, the form names the key and keeps
   the submitted recipe for correction. The schema version requires the number 1. Each node has
   one kind written as text. If a manager supplies a list or object for the kind, the error names
   the node and the manager can correct the recipe before saving.
   Staff can open the complete register of active and retired units from their storage class,
   including units beyond the first 100 shown on the class record. Staff can review the full
   change history for sites, rooms, units, racks and shelves, boxes, storage classes, container
   types and templates. The first History page shows the latest changes. Each page lists up to
   50 entries in chronological order. Staff can follow older pages without losing their place
   in Moves on a box or rack record. Staff can open a register of all boxes using a particular
   container type version, including retired boxes that still fix the grid. A template version
   previews the first 100 units by code and links to the full register of active and retired
   units created from that version. CSV exports respect the selected version and status.
2. Occupancy is visible per unit, rack and box. From a storage list or a location record, staff
   can select a positive Free count to see available positions in that room, unit, rack, shelf or
   box. On Free positions, staff can search active racks, shelves and boxes by code, name,
   path within the unit or storage unit code. The location pickers load matches in pages.
   Selecting a position opens its cell in the box grid. On an active box, staff can follow the
   Blocked count to read the recorded reasons in grid order and locate each affected well.
   A retired box retains its grid and recorded block reasons. Every position is shown as unavailable.
   The Racks and shelves register shows the full path within the unit to each listed location. Boxes and
   Free positions show the path to the rack or shelf holding each box. These paths match the
   CSV exports. When staff filter Boxes or Free positions by rack or shelf, the results include its
   nested contents even if the location moves during the search or export. Each row shows the
   path where it matched. Other location filters still apply. The storage unit record shows these paths for the first 100 racks and
   shelves and the first 100 active boxes, alongside the full counts. From either panel, staff can open
   the unit’s complete register, including retired records, and search or export it.
   Selecting a box’s rack or shelf path opens its current holding location. From an active or
   retired rack or shelf, staff can list and export active and retired boxes recorded there or
   in its descendants. They can also list and export the specimens currently stored in those boxes.
   From a freezer or tank record, staff can open the Specimens register for the whole storage unit.
   The register and its CSV include only specimens currently occupying a position in that unit.
   Staff can combine Storage unit with Rack or shelf, Box code and Quantity unit. Each row shows the location
   where the specimen matched the filter, even if a rack moves during the read. Sorting Boxes by
   container type orders the rows by grid code and numeric version across pages and in the CSV.
3. A technician registers a specimen. The system assigns an opaque ID. Type, container, amount
   with unit, collection and processing times, and an optional coded participant and collection
   are recorded. On Register specimen, collection, processing and registration times accept up to
   six fractional digits. Staff can enter an unambiguous repository-local time without an offset
   or include the source UTC offset to distinguish the two occurrences of a repeated time.
   The specimen record shows collection, processing and registration times in repository time, including
   seconds, any fractional seconds and the UTC offset for each instant. Registered also shows who
   registered the specimen and when the system recorded it if that instant differs. Administrators and managers can
   open Correct specimen and correct collection and processing times with the same precision and offset options.
4. Labels print as a PDF with a barcode; scanning or typing an ID in the top bar opens the record.
5. A specimen is placed in a free position. Two people cannot store into the same position.
   On the Specimens register and the specimen record, the current storage path opens the box grid
   at the occupied well. After check-out the link disappears. On check-in it points to the new position.
6. A checked-out specimen is split into aliquots or derivatives. Each child is a specimen with a
   parent link and its own ID, amount and position. The parent’s ledger records the debit in
   the parent’s unit and preserves the quantity entered for the split, including trailing zeros.
7. Check-out and check-in are recorded events with who, when and why. Time out of storage is
   computed, never typed. For placement, relocation, check-out, check-in, hand-over, splits,
   quantity changes, holds, observed thaws and disposal, the occurrence time defaults to the
   instant the form opens. Staff can enter repository local time or a time with a source UTC
   offset, with up to six fractional digits. An earlier time, even within the same second as
   the latest event, is refused and the form shows the exact boundary for retry.
   The Custody events table shows each event in repository time with seconds,
   any fractional seconds and the UTC offset. Each correction identifies the event it corrects by
   kind and exact occurrence time. The same precision and UTC offset appear on all entries in
   specimen History, including the event named by a custody correction. The correction
   form shows the selected event’s time.
   When correcting an individual specimen movement, administrators and managers can match its exact
   occurrence time and UTC offset, movement kind and recorded route. If these match another choice,
   the form also shows the recording time and unique movement reference. The specimen’s History
   identifies the original movement with these details and its reference.
   A thaw is recorded when it is observed; an unknown thaw history stays
   marked unknown.
8. A box or rack moves with all its contents in one recorded event. Staff can page through
   all moves recorded for that container, with the original route, item count, actor and reason.
   Move and correction forms list destinations with a free slot of the right kind and enough
   levels for the container and its contents. Staff can move within the same parent when another
   slot is free. When recording or correcting a move, staff can use the exact time the form opened or enter
   the occurrence time to microsecond precision. A UTC offset distinguishes repeated local times.
   The storage overview, container record and correction form show when a move occurred in the
   repository time zone, including seconds, any fractional seconds and the UTC offset.
9. Disposal records reason, method, who and when, needs approval by a different person holding
   that permission, frees the position and keeps the electronic history. A hold blocks disposal.
   Staff can download the seven disposal request register columns across all matching pages in
   the selected order, including requests they made or those awaiting their approval.
10. Specimens import in bulk from CSV with a validation pass before anything is committed.
    Administrators, managers and technicians can download the six import register columns for
    all files matching their search, in the selected order. Each validation has its own row.
    When file contents match a previous upload, validation reports the latest registration
    from those contents. If no registration exists, it reports the latest validation.
    Staff can still register a separate set of specimens from a new validation.
    The initial quantity entry retains the supplied decimal text and unit. CSV validation flags a
    quantity longer than 80 characters after trimming surrounding whitespace and blocks the file.
    The row preview shows collection, processing start and processing completion in repository
    time, including each recorded second, fractional second and UTC offset.
    Specimen and temperature-reading CSV validation flags offset-free times that repeat or
    do not occur in the deployment time zone. Explicit offsets identify the recorded instant.
    On new uploads, a collection, processing or measurement timestamp with more than six fractional
    digits blocks the whole file. The result identifies the row and column for correction.
    New specimen imports identify each row by its starting line in the source file, including
    after quoted fields spanning several lines. Validation identifies the starting line of a record
    with an unfinished quoted field or extra text after its closing quote and blocks registration
    for the whole file. Earlier imports retain their CSV record numbers.
    On a committed import, each linked specimen ID appears beside the row key and source reference
    saved during validation, in file order. Staff can preview and download labels for every registered specimen
    in file order, in groups of up to 200 per PDF.
11. Lists filter, sort, paginate and export to CSV. Storage, specimen, distribution, equipment and quality
    registers and catalogues show Export CSV for valid filters with zero to 10,000 matches. Larger selections
    show the row limit so staff can refine their filters, and invalid filters show errors. The
    export uses the matching rows across all pages at download time in the selected order. The
    specimen CSV keeps the system recording time in `registered_at_utc` and appends
    `registration_occurred_at_utc` from the registration custody event. Both use UTC and retain
    fractional seconds. If the event is missing, its occurrence time is blank. Each
    successful export records the number of data rows in the file, including zero. If the selection grows past the limit
    before download, staff return to the originating list with their filters and sort order so
    they can narrow the selection and retry.
12. Every change to a specimen, position, status or storage definition is traceable: who, when,
    old value, new value, reason. Controlled fields require a reason to change. Administrators
    and managers can review the complete history of a specimen or distribution catalogue entry
    from its edit form, starting with the latest changes.
13. Sign-in, optional two-factor authentication, roles, announcements on the sign-in page,
    in-application page help, light and dark themes and the audit trail work as they do in
    [OpenBGA Environmental LIMS](https://github.com/openbga/environmental-lims), whose platform layer OpenBGA Biorepository shares.
    Choosing a form from an action menu closes the menu. Dismissing the form returns keyboard
    focus to the menu button on the original page.
    On Record retention, staff can read the previous and new wording for every statement change,
    including a cleared statement, alongside its reason, author and time.
14. Equipment (tanks, freezers, monitors, supply dewars) is tied to its storage unit, with service
    events and the due dates the repository enters, an LN2 level and fill log, temperature
    readings entered or imported, and excursions reviewed by a second person that capture the
    specimens in the unit when closed. Operators can place manual holds on selected affected
    specimens, with an attributed reason and excursion history. Staff can page through every service
    event for an asset and follow a due date, correction or withdrawal to the exact log entry.
    Staff can browse every audit entry for an equipment or excursion record, starting with the
    latest 50 changes, while keeping their place in the service log or affected specimen list.
    Staff can browse all effective readings for the excursion’s equipment within its exact time
    interval, in chronological order, independently of the specimen list and audit history.
    Each column in a logger CSV needs a distinct heading. Every nonblank row must have one cell
    per heading, including empty cells for optional values. Probe positions allow up to 80
    characters and notes up to 4,000 after trimming surrounding whitespace, as in manual entry.
    If either value is too long, the result identifies the row and column and blocks the whole file.
    Staff can review every validated reading from an imported CSV in file order before committing
    the whole file, and revisit those rows after commit. When staff record a file, the target must
    still accept readings and any named device must still be a temperature monitor. If either
    asset is retired, the whole file stays uncommitted and the error identifies the affected row.
    From a committed file, staff can open and export just its current readings, even when
    another upload has the same file name. The register
    shows corrected values and omits withdrawn readings. The file preview, readings register,
    equipment record and excursion show measurement times in the repository time zone with
    seconds, any fractional seconds and the UTC offset. The readings CSV appends the exact UTC
    timestamp to the existing columns so staff can distinguish readings within the same second or
    repeated hour. When entering or correcting one reading, staff can supply the measurement
    time to six fractional digits and include a UTC offset for a repeated local hour. Correcting
    another field preserves the exact measurement time, including for imported readings.
    New audit entries for manual readings and corrections retain that precision.
    All staff can export the seven
    temperature-reading import register columns across pages for the selected file name search,
    validation state and sort.
15. A study governs collections; consent records and withdrawals are recorded per coded participant
    and study; a request is decided by a second person; allocation, picking, packing and dispatch
    each pass one gate that quotes the recorded fact behind any refusal; the manifest is frozen at
    dispatch; receipt and returns are recorded, and returned material is held for review.
    Staff can browse every audit entry on a study, consent, agreement, request or shipment,
    starting with the latest 50 changes.
16. Staff can audit a box against a frozen expected inventory, record observed contents and
    discrepancies, and retain completed or cancelled audits without changing custody or stock.
    Observations can be entered manually or loaded from the normalized scanner CSV format for
    one box, then reviewed before completion. Staff can export the six register columns for
    all matching audits, including each frozen box code and full creation reason.
17. Staff can report a deviation, record investigation, corrective action and effectiveness
    evidence, and submit it for a separate manager's review. Corrections, returns and reopening
    keep the earlier record and reason without changing inventory or holds. Staff can export the
    six deviation register columns for a search and status in the selected sort order. The
    individual report holds the investigation, review and history.
18. Managers assign staff training with an optional deadline, record completion and assessment
    evidence, and retain corrections and cancellation. Staff can find assignments and renewal
    dates that need attention and export the filtered register in its displayed order. The CSV
    includes register columns only. Completion evidence, assessment and history remain on the
    individual record. Training does not change operational permissions.

The demonstration uses clearly fake names such as "Example Biorepository" and participant codes
like "P-000123".

## Domain rules that must be right

These are the rules where a plausible but wrong implementation misleads a repository. "Project
rule" means no source read states it; it is a design choice.

| Topic | Rule | Basis |
|---|---|---|
| Identifier | Specimen ID is system-assigned, unique, and carries no location, participant, study or date meaning; each aliquot or derivative gets its own ID and records its parent | NCI C.6.1.2, C.6.2.1, C.6.2.2; ISBER I3.2 |
| Labels | Human- and machine-readable, and lead back to the inventory record | NCI C.6.2.2 |
| Location | Location is a hierarchy down to the position and is updated when the event is recorded. Whole boxes and racks move as one event | NCI C.6.2.4; ISBER I3.1 |
| Audit trail | Computer-generated, time-stamped; records create, modify and delete with who, when, old and new value and why; a change never obscures the earlier entry; kept as long as the record | 21 CFR 11.10(e); NCI C.6.2.6; ISBER I3.6 |
| Occupancy | One specimen per position, enforced by the database and rechecked under lock | Project rule |
| Vapor phase | LN2 vapor-phase storage is described as at or below −150 °C, warmer with distance from the liquid; the top of a vessel should stay below −140 °C and the gradient should be measured. Storage class and nominal temperature are recorded as stated and never used to refuse a record | ISBER 5th ed. (LN2 vapor-phase passages); IARC TP44 glossary; NCI C.2.8.2 |
| Quantities | Exact decimal with an explicit unit; the amount is a ledger of additions and removals; no implied conversion between units | Project rule |
| Time | Events store when they occurred and when they were recorded; future times and times before the item's latest event are rejected | Project rule |
| Retrieval and thaws | Record the date and time of retrieval; record thaw and refreeze episodes and storage deviations | NCI C.2.8.1, C.2.9; ISBER J3.8 |
| Disposal | Never deletes the specimen or its history; approval is a separate person's decision and the act is recorded separately | Project rule, following the audit-trail rule above |
| Consent tracking | Consent, or the reason it was not required, is tracked for each specimen and is retrievable when specimens are retrieved; the system can tell when a participant revoked consent | NCI B.5.1, B.5.4.1, B.8.1.3 |
| Refusal | A person who was asked for broad consent and refused cannot have that refusal waived for storage or secondary research use; a recorded refusal therefore blocks even under a study-level determination | 45 CFR 46.116(e)(1), (f)(1) |
| Withdrawal | Options include no further contact and no further use (remainder disposed); the system records the withdrawal and supports disposal. Analysis of material already distributed is generally not prohibited, so the product lists it for follow-up and recalls nothing | ISBER C2.2.5; NCI B.5.7 |
| Request review | Requests get scientific and/or administrative review for consistency with consent, ethics approval, agreements and availability; conflicts of interest are documented. Neither source states a self-approval rule; nobody deciding their own request is a project rule | ISBER K2.2; NCI B.8, C.1.2.2 |
| Agreement before shipment | A material transfer agreement and a requisition from inventory exist before any shipment | NCI C.2.10.2.1; ISBER K3 |
| Shipment classification | Category A or B assignment rests on the source's medical history or professional judgment, so the software records the shipper's declaration and never classifies. The emergency contact, dry-ice net mass and hazmat training are recorded as declared | 49 CFR 173.134(a)(1), 173.199(a)(7), 173.217, 172.704 |
| Manifest and verification | A manifest lists specimen IDs, types, amounts with units and the study; the recipient verifies against it and reports discrepancies, condition and logger output | ISBER L4.1, L4.5; NCI C.2.10.2.2 |
| Dates on manifests | All date elements except year are identifiers under HIPAA Safe Harbor, and a limited data set (which keeps dates) needs a data use agreement, so collection dates stay off the manifest | 45 CFR 164.514(b)(2)(i), (e) |
| Retrieval of requested material | Confirm every requisitioned specimen was retrieved and document missing ones (recorded as "not found") | ISBER J7.2 |
| Returns | Restocking returned, unused specimens is not recommended but must be tracked | NCI C.6.2.3 |
| Depletion | Depleting remaining stock "may require" approval; the product shows stock and does not gate it | ISBER J7.2; NCI B.8.1.4 |
| Excursions | Storage deviations and out-of-range events are recorded, documented and available for reporting. No source read requires a second person to sign off an excursion; supervisory or QA review of deviations is the closest, so the second-person close is a project default | NCI C.2.8.1, C.2.8.2, C.3.3; ISBER J3.5 |
| LN2 log | LN2 level, consumption and storage temperature are critical parameters; record the level before and after a manual fill; consumption is derived from the levels | ISBER H2.2 |
| Maintenance and calibration | Maintenance records carry description, date and who did it; calibration records name the reference device; intervals are set by the repository, so the product enforces none | ISBER H12.1, D3.6.2.2 |
| Training | Retain staff training and competency assessment evidence; the repository defines its curriculum, assessment and schedule | NCI C.1.2 and C.3.2 recommend periodic training, assessment documentation and training records; this workflow is a project choice |
| Deviations | Retain deviation and corrective-action records as part of the repository's quality system. The software records staff assessments; its second-person review and required narratives are product choices | NCI C.3.1–C.3.2 recommends QMS corrective actions and deviation/CAPA records; it does not prescribe this workflow |

### Why this shapes the design

- **Never overwrite.** Corrections add a record with a reason. History is the product's main trust
  feature, and the database refuses updates and deletes on history tables.
- **Records, not judgments.** Consent, classification, merit and specimen quality are decided by
  people and committees. The product records what they decided and refuses steps the records do
  not support.
- **Second person on irreversible steps.** Disposal approval, request decisions, excursion close
  and consent reinstatement are made by someone other than the person who started them, checked on
  the server.
- **Time is computed.** Time out of storage, time away and thaw counts come from recorded events,
  so they cannot be typed in or drift.

## Milestones

| Milestone | Scope | Status |
|---|---|---|
| 0. Platform | Sign-in with optional two-factor authentication, announcements, four staff roles, shell and themes, audit trail, page help, tests, CI, container and Render Blueprint, presentation page | Built |
| 1. Storage | Storage tree, container types and grids, templates, occupancy views, free-position search, blocked positions, box and rack moves | Built |
| 2. Specimens | Registration with exact times, collection and processing time corrections, aliquots and derivatives, placement, check-out and check-in, freeze-thaw, holds, disposal with approval, custody history | Built |
| 3. Throughput | Labels, scan-to-lookup, CSV import, search, exports, full synthetic demo, browser journey | Built |
| 4. Governance and distribution | Studies and collections, consent records and withdrawal with escalation to destruction while retaining holds, requests with approval, allocation and pick lists, shipments and manifests, receipt, returns, agreements | Built |
| 5. Equipment and quality | Equipment records, service events and due dates, LN2 level and fill log, temperature readings, reviewed excursions and explicitly selected manual holds from excursions; box inventory audits with manual entry and normalized scanner CSV import; deviations with investigation, corrective action and separate manager review; staff training assignments, completion and assessment evidence, explicit due dates and retained corrections | Built |
| 6. Role dashboards | A dashboard for each role: the bench dashboard for technicians with the shared dashboard frame, the manager dashboard for managers and administrators, the repository status page for viewers, and a repository indicators page for managers | Next, in the order of its four items |
| 7. AI assistant access (MCP) | A Model Context Protocol server inside the application, off until an administrator switches it on, through which a person connects an AI assistant that reads as that person: connections first, then look-ups. Read only | Next, in the order of its two increments |
| Later | Monitoring ingest and alarms, requester accounts, billing, site-scoped permissions | Later, each when a repository needs it |
| Exploring | Standards exports (SPREC, MIABIS), electronic signatures, spatial storage maps | Not committed |

Milestones 6 and 7 are next, in that order. Build their items in the order below; each is sized
for one increment. Later and exploring items need a demonstrated repository need or the
dependencies described below.

The public [roadmap](../website/about/roadmap/index.html) carries the same order without dates.
Change it in the same increment when an area ships or the order changes.

### Milestone 6: role dashboards

Today every role lands on the same dashboard (`core.views.dashboard`): announcements, the storage
census, the specimen journey, one table of work queues with rows hidden by role or permission,
and the ten most recently stored specimens. Every queue count already equals the rows its link
opens (`tests/test_dashboard_counts.py`). Milestone 6 keeps that rule and gives each role the
page for its own work: what needs the person now, then what is at risk, then, for managers
only, how the repository is doing.

Why this order: the frame and the bench dashboard come first because the bench is where most
sign-ins happen and because the frame has to be proven by one real page before others use it.
The manager dashboard follows because it carries the second-person decisions that hold up other
people's work. The viewer page reuses the manager page's risk sections. The indicators page comes
last because it is the only item that calculates period figures from event history. No other
roadmap item has to come first: nothing is in progress and no review follow-up is recorded.

Rules for every item in this milestone:

- **Roles.** The code's roles are used as they are: `admin`, `manager`, `technician`, `viewer`,
  and the per-person permissions `accounts.approve_disposal` and `accounts.approve_distribution`.
  `admin` implies `manager`, so administrators get the manager dashboard. No role is added.
- **Counts are the lists' counts.** Every number is a link to an existing list with a filter
  applied, computed with that list's own filtered queryset and the same server-side scope, so the
  number on the dashboard equals the rows the link opens at the moment of reading. Where a needed
  filter does not exist, the item adds it to the list (with its page help) rather than building
  a second list.
- **Thresholds.** The product sets no time-out-of-storage, thaw, hold-age or turnaround limit
  (working assumptions). Dashboards show counts, the age of the oldest item and short lists of
  the oldest; they do not label anything late unless the repository entered a date. The existing
  display horizons are reused: 30 days for maintenance and training due, 60 days for agreements
  and consent expiry. They are display choices, said so in page help.
- **Privacy.** No participant code, collection date, free-text note or other donor-related value
  appears on any dashboard. Short lists show specimen IDs, storage paths, record numbers and staff
  names, which the person can already read in the lists. Counts are not broken down by
  participant. Dashboards are staff-only; there is no portal.
- **Claims.** A figure counts records. No page says the repository is compliant or that a figure
  meets a standard.
- **States.** A queue with nothing waiting is one quiet line that says so; a section where
  everything is zero says "Nothing waiting" in words. A section the person's roles cannot see is
  absent, and so is a section whose module (Django app) is not installed. A section whose
  calculation fails shows an error message in place and the rest of the page renders. Each page
  shows when its figures were calculated (a `<time>` element in repository time). Pages render on
  the server; there is no client-side loading state.
- **Presentation.** Follows `docs/ui-standards.md`: Overview page type, both themes, phone and
  desktop, keyboard, status capsules with words and icons (never colour alone), queue tables
  whose label is the link. No chart library is added. At most about seven sections per page.
- **Cost.** Figures are calculated on each request, not stored. Each page's query count is
  asserted by a test and does not grow with the number of specimens, units or requests: the
  same count on the minimal seed and the full demonstration.
- **Leaves out** for the whole milestone: a dashboard builder, per-person arrangement or hiding of
  sections, real-time push or polling, email or other notifications, export to business-
  intelligence tools, comparison between repositories, forecasts.

#### 6.1 Dashboard frame and the bench dashboard

- **Who and why.** `technician`, and anyone whose highest role is technician. The page answers:
  what do I put away, return or finish next; which equipment needs me today.
- **Frame.** A small declaration in `core` lists each dashboard (key, title, URL, which roles
  open it) and its sections (title, module, a visibility check, a function returning queue rows
  in the existing `{label, count, url, oldest_at, note, tone}` shape). `/` shows the person's
  default dashboard: the manager dashboard when their effective roles include `manager`, else the
  bench dashboard when they include `technician`, else the repository status page. Each dashboard
  also has its own URL, checked on the server; under the title the page links, in its content, to
  the other dashboards the person may open. Until 6.2 and 6.3 are built, managers and viewers
  keep today's page at `/` unchanged.
- **Work first.** Specimens: Registered, not stored; Checked out, with a short list of the five
  longest out (specimen ID, who checked it out, time out of storage as the clock capsule);
  Approved disposals to record. Distribution: Approved requests with allocations to pick;
  Shipments packed, awaiting dispatch; Dispatched shipments without a recorded receipt.
  Equipment: Readings outside limits without an excursion. Each row: count, age of the oldest
  item, link to the filtered list. These definitions are the current ones in page help.
- **Mine.** My training due: training assignments to me that are past their due date or due in
  the next 30 days, and my completed training whose renewal date has passed or falls in the next
  30 days, with the earliest date shown. Adds to Training records a "Mine" filter (trainee is the
  signed-in person) and a Due value "Overdue or due in 30 days" that covers both assignments and
  renewals; the row links to that combination.
- **Risk next.** Open temperature excursions; LN2 vessels below their low level; Maintenance and
  calibration overdue; Maintenance and calibration due in 30 days. Same definitions and links as
  today. The storage census path bar stays.
- **Kept from today.** Announcements and the specimen journey drawing (it shows the bench flow).
  Recently stored moves below the queues and shows five rows instead of ten.
- **Stored facts.** All figures come from existing records and events; nothing new is recorded.
  There is no expected-return time on a check-out, so no check-out is called overdue.
- **Performance.** None on this page.
- **Done means.** On the public demonstration, `demo_technician` lands on the bench dashboard and
  every section shows at least one item from the seeded data (the seed adds a training assignment
  for `demo_technician` due within 30 days if none exists). Each number opens a list with the same
  count. `demo_manager`, `demo_admin` and `demo_viewer` still see today's page. Page help for the
  dashboard and Training records is updated; the counts test covers the new rows; a query-count
  test fixes the page's queries; a browser journey signs in as the technician and follows one
  queue. Changelog entry added.
- **Depends on.** Built milestones 2 to 5. **Leaves out** the milestone-wide list above and an
  overdue rule for check-outs.

#### 6.2 Manager dashboard

- **Who and why.** `manager`, and `admin` through the manager role. The page answers: which
  decisions are waiting for me and for how long; which follow-ups are open; what expires or falls
  due soon; where storage is running out.
- **Decisions waiting for me.** Disposal requests awaiting my approval (only with
  `approve_disposal`); Requests awaiting my decision (only with `approve_distribution`);
  Excursions awaiting my review; Deviations awaiting my review: deviations awaiting review that
  the person neither created nor last submitted (adds an "Awaiting my review" filter to
  Deviations, using the same exclusion the review service enforces). Each row: count, age of the
  oldest since it was requested or submitted, link.
- **Follow-ups.** Approved requests with nothing allocated: approved requests with no allocation
  in the Allocated, Picked or Shipped state (adds a filter to Requests); Returns awaiting review;
  Withdrawals needing follow-up (current definitions).
- **Risk next.** Agreements expiring or with reporting due within 60 days (current); Consents
  expiring: consents in the Consented state whose current record's expiry date has passed or falls
  within 60 days (adds an "Expiring within 60 days" filter to Consent); Staff training overdue:
  assignments past their due date plus completed training past its renewal date (the Training
  records Due filter, both values, as two rows); Maintenance and calibration overdue (current).
- **Storage capacity.** The five active storage units with the lowest share of free positions,
  each with free and installed positions as numbers and the share in words, linking to Free
  positions filtered to that unit. Figures from the storage census already shown in the path bar.
- **How are we doing.** One link to Repository indicators (6.4) once it exists; no figures here.
- **Kept from today.** Announcements, and the specimen journey drawing below the sections above:
  for a manager it shows how much work stands at each stage.
- **Basis.** Second-person decisions: product rules above. Capacity: ISBER Best Practices, 5th
  ed., J8 (monitoring storage space, identifying empty locations).
- **Done means.** `demo_manager` and `demo_admin` land on this page; every section shows at least
  one item from the demonstration (the seed adds a deviation submitted by the technician, an
  approved request without allocation and a consent record expiring within 60 days where none
  exists). The manager can open the bench dashboard from a link under the title. Counts equal the
  linked rows for the manager, the administrator and a manager without the approval permissions;
  a query-count test fixes the page; page help for the dashboard and the three lists with new
  filters is updated; the presentation site and README screenshot of the dashboard and its alt
  text are replaced to match the page they now show. Changelog entry added.
- **Depends on.** 6.1. **Leaves out** an access review of accounts (an open question for
  administrators; the only account list today is the Django administration site).

#### 6.3 Repository status for viewers

- **Who and why.** `viewer`. Viewers act on nothing; they oversee. The page answers: where is
  work waiting across the repository and for how long; what is at risk now.
- **Work waiting, repository-wide.** Counts and oldest age for: disposal requests awaiting
  approval (any requester), requests awaiting a decision, excursions awaiting review, deviations
  awaiting review, returns awaiting review, specimens checked out, specimens on hold. These are
  not personal queues; each links to the list filtered by state. A viewer who holds
  `approve_disposal` also sees Disposal requests awaiting my approval, which links to the same
  queue as on the other pages.
- **Risk.** The manager dashboard's risk and capacity sections, read-only, with the same
  definitions: agreements and consents in their 60-day horizons, training overdue, maintenance
  overdue, open excursions, LN2 vessels below their low level, the five fullest units.
- **Done means.** `demo_viewer` lands on Repository status; every section shows an item from the
  demonstration; counts equal the linked rows for a viewer; no action button appears; query-count
  test; page help; changelog entry. After this item nobody sees the old combined page, and it is
  removed.
- **Depends on.** 6.2 (its sections and filters). **Leaves out** personal queues for viewers.

#### 6.4 Repository indicators for managers

- **Who and why.** `manager` and `admin`. A report page, linked from the manager dashboard, for
  periodic review: is decision and dispatch time changing, how many specimens come in and go out,
  how quickly excursions and deviations are closed, how accurate the inventory is.
- **Period.** Calendar months in the repository time zone (`TIME_ZONE`): the last 12 complete
  months and the current month to date, each indicator a table with one row per month and a
  total line for the 12 complete months beside the total for the 12 months before them. Elapsed
  times are calendar time (the product has no working-day calendar), reported as median and 90th
  percentile with the number of cases. Calculated on request.
- **Indicators.**
  1. Request decision time: for each request decision recorded in the month, the time from its
     submission to the decision being recorded. Returned-for-changes decisions count as
     decisions. Requests cancelled before a decision are not counted. This measures recording in
     the system, not when a committee met.
  2. Approval to dispatch: for each shipment dispatched in the month, the time from the latest
     approval of its request recorded before dispatch to the dispatch. Cancelled shipments are
     excluded.
  3. Specimen flow: specimens registered, dispatched, disposed and returned in the month, from
     the registration, dispatch, disposal and return custody events by occurrence time; an event
     with a custody correction counts as the specimen's History presents it after the
     correction. Aliquots and derivatives are counted
     with primaries and shown separately.
  4. Excursions: excursions opened in the month, and for excursions closed in the month the time
     from opening to the latest close; open excursions at month end.
  5. Deviations: deviations created and closed in the month, the time from creation to the
     latest close for those closed, and open deviations at month end.
  6. Inventory accuracy: completed inventory audits in the month, distinct boxes audited,
     positions audited, and the share of audited positions recorded as missing, unexpected or
     mismatched (from the counts saved at completion; cancelled audits excluded); and allocations
     marked "Not found at its location" during picking in the month.
  7. Recipient-reported exceptions: items on receipts recorded in the month and the share with a
     receipt exception (missing, damaged, arrived thawed, does not match, other).
- **Drill-down.** Each month's count links to the list of the records behind it where the list
  can filter by that date range (adds date-range filters to the lists that lack them); a median
  or share is not a link.
- **Presentation.** Tables first. A small server-drawn line per indicator is optional and, if
  present, is decorative beside its table, which stays the text alternative. No targets are
  shown: the repository sets its own.
- **Basis.** ISBER Best Practices, 5th ed., D3.8.4 (key performance indicators such as receiving
  and distributing rates and remediation of non-conformities) and J8 (periodic inventory audit);
  NCI Best Practices for Biospecimen Resources, 4th ed. (January 2026), C.1.6 (turnaround time and
  distribution as indicators) and C.3.2 (key process indicators, inventory audit); ISO 20387:2018
  clause 8.9 (management review inputs), not read in full and cited for its clause only.
- **Done means.** On the demonstration, every indicator shows at least one non-zero month (the
  seed spreads its existing events over the last months if needed); the totals match a direct
  count in tests; a query-count test bounds the page independently of the number of months'
  records; page help states each definition; changelog entry added.
- **Depends on.** 6.2. **Leaves out** satisfaction scores and specimen quality results (not
  recorded), cost figures, per-study or per-participant breakdowns, targets and exports of the
  page.

### Milestone 7: AI assistant access (MCP)

Decided 2026-12-09. Staff who use an AI assistant want it to find a specimen, a free position, a
shipment or an excursion without copying text by hand, and the Model Context Protocol is the
common way an assistant connects to an application. The roadmap listed this as an exploring item
("MCP support"); it is now planned. An assistant reads only what the signed-in person can already
see, with the same permissions, and every change still happens in the application with its audit
trail. Nothing is changed, decided, approved or signed through an assistant.

Why this shape. Whoever runs an assistant holds what is sent to it, so the repository decides
which assistants connect and what they receive: the list of allowed assistants starts empty, and
every kind of content beyond record facts starts off. An assistant has no rights of its own; each
call is checked as the person stands at that moment, so a role removed or an account deactivated
takes effect on the next call. Text in a record is data, and an assistant can be misled by it, so
look-ups are narrow, paged and limited. Assistant access adds no count or indicator of its own.

What the product holds that shapes the classes below. The product is designed to hold no donor
identity: a participant is a coded identifier with no name, contact, record number or birth date
(working assumptions, above). It does store exact collection and processing times, consent and
withdrawal records, agreements, and requester and recipient contact details. Every role reads all
of these on the pages today, consent and agreement pages included, so what an assistant receives
is narrowed by the classes of fields, not by role. All date elements except the year are
identifiers under the de-identification rule the manifest default already follows (Dates on
manifests, in Domain rules), and so is any unique code; hence collection and processing times are
returned by year and the participant code is withheld unless the repository switches the
participant-level class on. Whether a repository's use of an assistant is covered by an agreement,
and which rules apply to the repository, is the repository's decision; the software records what
it sent and to whom.

Rules for both increments:

- **Roles.** The code's roles are used as they are: `viewer`, `technician`, `manager`, `admin`,
  and the per-person permissions `accounts.approve_disposal` and `accounts.approve_distribution`.
  There are no requester, client or portal accounts. No role is added.
- **Settings.** An Assistant access page under Repository, for the `admin` role only, built like
  Announcements: the role is checked on the server, the form carries the stale-edit token so a
  change made by someone else in the meantime is refused with the input kept, and each change
  writes an audit event in the same transaction. Beyond that pattern, each change asks for the
  person's password again (the confirmation step the account pages already use) and takes a
  reason, recorded with the event. Settings are not signed; the product has no electronic
  signatures.
- **Records.** Every approval, refusal, renewal, ended connection and call is recorded,
  append-only, with the account, the connection and its assistant, what was asked for by name,
  the outcome and the request identifier, never the content of a request or of an answer. A
  look-up is recorded the way an export or a printed manifest is today: who, which assistant,
  which look-up, how many rows, which classes were included, and for a look-up that opens one
  record, which record; never the search text and never what was returned.
- **Text in a record is data.** The wording of a look-up and the server's instructions to an
  assistant are fixed text in the code and never contain anything from a record. Answers are
  structured and described.
- **No figures of its own.** Where a look-up would overlap a dashboard count, it returns the
  records and leaves the figure to the page that defines it.

#### 7.1 Connections

- **Delivers:** a Model Context Protocol server inside the application, off until an
  administrator switches it on, through which a person connects an AI assistant that then acts
  as that person and as nobody else. The Assistant access page holds the switch; the roles that
  may connect, none at the start; the assistants allowed, as hosts whose client metadata
  documents are accepted and as clients registered by hand with their redirect addresses, also
  none at the start, so nobody connects until the repository names a role and an assistant;
  whether a second factor is required to connect, on at the start, because the product does not
  enforce one at sign-in; the longest life of a connection, 1 to 90 days and 30 at the start; the
  days without use after which a connection ends, 1 to 30 and 7 at the start; and the calls a
  connection may make in a minute, 60 at the start. Changes follow the settings rule above. While
  the switch is off, the server's address and its discovery addresses answer as not found, and
  switching it off ends every connection. To connect, a person signs in as they always do,
  confirms their password, and approves a page that names the assistant, the host they will be
  sent back to, with a warning when that is their own computer, and what the assistant will be
  able to read. While a second factor is required, an account without one is refused at that page
  and told how to add one. The application is the authorization server for this one address:
  authorization code with PKCE (S256) only, redirect addresses matched exactly, the issuer
  returned with the code, tokens issued for this deployment's address and refused when issued for
  another, kept only as digests, an access token good for at most 15 minutes and a refresh token
  replaced at each use, where a replaced one presented again ends the connection. A client's
  metadata document is fetched over HTTPS, from public addresses only, without following
  redirects, within a size and a time limit. Each person sees their connections on their account
  pages, with the assistant, the day approved, the last use and the end, and ends any of them;
  administrators see every connection and end one with a reason. The server speaks the current
  revision of the protocol over HTTPS with one JSON answer to each request, no session and no
  stream, checks the request's headers against its body and its origin against the deployment's
  hosts, and also answers clients of the earlier revisions that open with a handshake. Each call
  is checked as the person stands at that moment: an account that is deactivated, no longer holds
  a role allowed to connect, or lacks a second factor the setting requires gets no answer, and
  the application's session cookies are never accepted at this address. In this increment an
  assistant can ask one thing, whom it acts for: the person's name and roles, the repository's
  name and which groups of look-up the connection may use. Nothing from a specimen or any other
  record leaves.
- **Adds, because the product lacks it today:** the product keeps no record of reads, so this
  increment adds the append-only record of approvals and calls described above; audit events
  carry no request identifier, so the identifier the application already returns with each
  response is stored on every assistant access record and on every audit event written from then
  on; no page lists audit events across records, so an Assistant access records page, for `admin`
  and `manager`, lists approvals, ended connections and calls with filters by person, assistant,
  look-up, outcome and date, and exports them as CSV like other registers, the export itself
  recorded as an output; browser sessions have no time limit set by the product, so connections
  carry their own longest life and idle end and never borrow a browser session; the second
  factor is optional and not enforced, hence the setting above; and sign-in limits are counted in
  each server process's memory, so the per-minute call limit of a connection is counted in the
  database and holds across server processes.
- **Basis:** the Model Context Protocol specification, revision 2026-07-28: one address that
  accepts POST and answers in JSON, no session, a discovery call every server answers, request
  headers that match the body, and authorization as an OAuth 2.1 resource server with protected
  resource metadata (RFC 9728), authorization server metadata (RFC 8414), resource indicators
  (RFC 8707), the issuer in the authorization response (RFC 9207) and client ID metadata
  documents (an Internet-Draft, not yet a standard); the same revision deprecates registration of
  clients by the clients themselves.
- **Depends on:** nothing unbuilt. The public demonstration allows no assistant unless its
  operator names one in a deployment setting, so the tests stand in for a connection.
- **Done means:** with the switch off, the server and discovery addresses answer as not found; an
  account connects only when its role and the assistant are allowed and, while the setting is
  on, it has a second factor; a deactivated account or a removed role gets no answer on the next
  call; a session cookie alone gets no answer; a refresh token used twice ends the connection;
  each settings change asked for the password and a reason and wrote an audit event; every
  approval and call appears on Assistant access records with its request identifier and without
  its content. Page help for the new pages; changelog entry.
- **Leaves out:** look-ups of records, which are 7.2; every change; registration of clients by
  the clients themselves; tokens a person copies into a client by hand; the protocol's resources,
  prompts, subscriptions and streams; assistants approved through an identity provider; and a
  model the application calls itself.

#### 7.2 Look-ups

- **Delivers:** look-ups an assistant makes as the person, each with fixed wording, a described
  input and a described answer, in groups the administrator switches on or off on the Assistant
  access page: storage (sites, rooms, storage units, racks and shelves, boxes, free positions);
  specimens (find by identifier, type, status, location or hold, and open one with its custody
  events and thaw events); disposal requests and their decisions; equipment, service events, LN2
  entries and temperature readings with their excursions; studies, consent and agreements;
  specimen requests, allocations and shipments; and inventory audits, deviations and training.
  The list of look-ups an assistant is given is the list that person may use at that moment. Every
  look-up applies the rules of the page that shows the same records, through the same server-side
  checks; a record the person may not open, or one in a group switched off, answers as not found.
  Answers come in pages of at most 50 rows in a stated order, and each record carries the address
  of its page in the application.
- **Classes of fields.** Every field a look-up can return is declared in one class:
  - *Record facts:* specimen and container identifiers, types, statuses, locations, holds,
    quantities with units, equipment and reading values with their limits, who recorded an
    event as the pages name them, and dates: collection and processing times by year only, every
    other date and time in full.
  - *Participant level:* the participant code, and collection and processing times in full.
  - *Consent and withdrawal:* consent decisions and dates, answers per scope category,
    restrictions, no-contact marks, withdrawals and escalations.
  - *Studies and agreements:* investigators, ethics and document references, data level and
    permitted use.
  - *Requester and recipient details:* institution addresses, investigator emails and
    telephones, ship-to and emergency contacts, and the names of who handed over, received or
    unpacked a shipment.
  - *Personnel records:* training assignments, completion and assessment evidence.
  - *Text people wrote:* reasons, notes, request purposes and conditions, deviation and
    excursion narratives.

  Record facts are returned when a group is on. Every other class is a setting on the Assistant
  access page, off at the start, and the page says that text people wrote can hold identifying
  text the product cannot detect. With the participant-level class off, no look-up returns the
  participant code or accepts one as input, and collection and processing times are returned as
  the year. A field with no class is never returned, and a test fails the build when a look-up
  would return one. Attachments and uploaded files, labels, pick lists and manifests are never
  returned, whatever the settings. The page lists every look-up with the fields it returns under
  the settings as they stand, from the declarations the server itself uses. Each look-up is
  recorded as described in the rules above.
- **Basis:** the Model Context Protocol specification, revision 2026-07-28, on tools (inputs
  validated, access controlled, calls limited and outputs cleaned by the server; the list of
  tools may differ with the authorization presented; a described answer conforms to its
  description); 45 CFR 164.514(b)(2)(i) for dates other than the year and for unique codes, as
  already cited under Dates on manifests.
- **Depends on:** 7.1, and the built storage, specimen, distribution, equipment and quality
  areas the look-ups read.
- **Done means:** a call made as each role returns only what that role's pages show; each class
  switched off removes its fields from every answer, and with the participant-level class off no
  answer holds a participant code or a collection or processing time finer than the year; a
  group switched off is not listed and answers as not found; no answer holds an attachment, label,
  pick list or manifest; every call appears on Assistant access records with its row count and
  classes and without its content; the settings page lists the same fields the tests observe.
  Page help; changelog entry.
- **Leaves out:** every change (registering, placing, moving, checking out or in, holding,
  requesting, approving or executing disposal, deciding, allocating, picking, packing,
  dispatching, recording consent or withdrawal: all stay in the application); files and their
  content; the audit trail and history of records; accounts, roles and settings; counts and
  indicators, which belong to the pages that define them; search across all text; and a model the
  application calls itself.

Open decisions, with the default applied: an assistant may connect, off until the repository
switches it on (decided 2026-12-09); its place in the order, which the maintainers can move; and
an assistant changes nothing.

### Future research: spatial storage maps

Explore a visual way to find stored material through buildings, floors and rooms, with cabinets,
freezers and tanks placed in their physical layout. Drill down to the existing internal storage
structure, boxes and positions, and locate a specimen in that context. This is an eventual
research direction, not a prioritized milestone or a delivery-date commitment.

Research how spatial layouts should relate to the existing storage records before choosing a
data model or interaction design. The current model has separate sites, rooms and storage units;
internal shelves, racks, towers and canisters use a typed hierarchy, followed by boxes and
positions. Buildings, floors and spatial coordinates are not implemented. A future map should
complement, not replace, the existing inventory, authorization and custody-history controls.

Research notes (2026-11-16): [ISBER Best Practices, fifth edition, I3.1, p. 133](https://cdn.ymaws.com/www.isber.org/resource/resmgr/best_practices/isberbestpracticeseng-5thedi.pdf)
recommends unambiguous physical storage locations, including building context, and retained
movement history. It does not prescribe separate building/floor tables or a map interface.

- **Working preference to evaluate:** optional structured buildings and floors above rooms, when
  multiple buildings or repeated room names make them useful. Keep simple single-building sites
  usable without invented floor/building records. Treat map placement as optional presentation
  data, separate from the authoritative storage and specimen relationships.
- **Alternatives:** room-level building/floor labels are a smaller initial change but weaker for
  consistent naming and shared floor plans. A general typed location tree accommodates irregular
  facilities but adds parent-type, cycle, same-site and move validation. Compare these against
  explicit building/floor records before committing to a schema; do not generalize the whole
  specimen-storage model merely to draw a map.
- **Migration questions:** preserve existing room, unit, box, position and specimen IDs and all
  historical events; introduce optional associations before verified backfill. Do not infer a
  building or floor from a room code. Review room-code uniqueness (currently per site),
  cross-site consistency, imports, exports, breadcrumbs and existing links. Distinguish correcting
  a map or room label from a real physical move, which must retain its reason and attribution.
  Plan compatibility and rollback before making associations required.

### Decisions a repository makes before real use

The product leaves these to the repository that runs it: whether real collection dates are
stored exactly; which roles exist and who may approve disposal and decide requests; whether
viewers may read agreements; any time-out-of-storage or thaw limits (recorded outside the product
today); label stock, adhesion at storage temperature and scanner verification; hosting, backup and
recovery ownership; MFA enforcement and account recovery; whether to switch on assistant access,
for which roles, assistants and classes of fields, and whether an agreement with whoever runs the
assistant is needed; and its own validation of the system for its intended use.

## Project decisions

| Date | Decision | Status |
|---|---|---|
| 2026-11-12 | Build OpenBGA Biorepository on the OpenBGA Environmental LIMS platform and pattern, sharing its platform layer so fixes can move between the two | Confirmed |
| 2026-11-12 | License: AGPL-3.0-only, as OpenBGA Environmental LIMS, with the same LICENSE, NOTICE and footer "Source code" arrangement | Confirmed |
| 2026-11-12 | Coded participants only; specimen IDs in `VP-000001` style; disposal approval is a permission granted per person | Working default |
| 2026-11-12 | Distribution defaults: structured consent scope categories, current record governs, the three withdrawal kinds, request decisions by a per-person permission, an agreement for every shipment, the manifest contents above, returns held for review, no override of a blocked step | Working default |
| 2026-11-12 | Equipment defaults: the repository enters every limit, low level and due date; second-person excursion close | Working default |
| 2026-11-15 | Deviation defaults: open, awaiting review and closed states; investigation/action/effectiveness narratives before submission; review by a manager other than the creator and latest submitter; retained history on return and reopening | Working default |
| 2026-11-15 | Training defaults: manager-managed assignments and evidence, optional competency assessment and dates, staff read access, retained corrections/cancellation; no automatic qualification or access gates | Working default |
| 2026-11-17 | Withdrawal escalation: retain an active no-use withdrawal and its holds while appending a destruction instruction; ordinary disposal approval remains separate; reinstatement excludes both instruction recorders | Working default |
| 2026-12-09 | AI assistant access (MCP) moves from Exploring to milestone 7: off until the repository switches it on, read only, record facts only until the repository switches other classes on | Working default |

## Evidence and limits

- Rechecked NCI B.5.7, pp. 16–17, directly on 2026-11-17 for withdrawal escalation. This
  voluntary guidance recommends documenting discontinuation actions, stopping further
  distribution when withdrawal applies to stored material, and respecting requests to destroy
  unused specimens whenever possible. It leaves the repository's response procedures to the
  repository; the append-only escalation and separate-person reinstatement checks are product
  choices. See the January 2026 primary source below.

- Rechecked NCI C.1.2 and C.3.2 directly on 2026-11-15 for training records. These recommend
  periodic training and documentation of training and competency assessments. Assignment states,
  manager access and optional renewal dates are product choices, not mandatory intervals.
- Rechecked NCI C.3.1–C.3.2 directly on 2026-11-15 for the deviation register. These are voluntary
  quality-management recommendations; the review sequence and required fields above are product choices.
- Read directly on 2026-12-09 for milestone 7: the Model Context Protocol specification,
  revision 2026-07-28 (changelog, transport, authorization and tools pages). The RFCs it names
  (RFC 8414, RFC 8707, RFC 9207, RFC 9728) were read as the specification cites them, not in
  full. The date rule reused for look-ups is the 45 CFR 164.514 text read for the manifest default.
- Read directly on 2026-11-12: NCI Best Practices for Biospecimen Resources, 4th edition (January
  2026), the sections cited above; ISBER Best Practices: Recommendations for Repositories, 5th
  edition (2023), the sections cited above; IARC Technical Publication No. 44 (2017), glossary and
  section 3.3; and the federal rules below in the eCFR (text as of 2026-11-10).
- The ISBER text was read in a full-text copy, not from ISBER's own site; obtain it from ISBER.
- NCI and ISBER are voluntary guidance. Their section numbers are cited so a reader can check the
  wording; the product's defaults are choices consistent with them, not requirements they impose.
- Not read: IATA Dangerous Goods Regulations (paywalled), PHMSA guidance pages, current CAP
  biorepository checklist items, ISO 20387, CLSI documents, HHS's interpretation of HIPAA
  "reliance" after revocation, state law, FDA 21 CFR 50 and 56, NIH data-sharing policy and the
  GDPR. Nothing here should be read as reflecting them. Regulatory statements are US federal.
- Not legal advice. A repository confirms its own obligations with its institution.

### Primary sources

| Claim area | Source |
|---|---|
| Identifiers, labels, lineage, location, audit trail, consent tracking, retrieval, shipping, returns | [NCI Best Practices for Biospecimen Resources, 4th ed., January 2026](https://dctd.cancer.gov/data-tools-biospecimens/biospecimens-biobanks/resources/best-practices/biospecimen-resources/appendices/2026-4th-edition-best-practices.pdf) ([landing page](https://dctd.cancer.gov/data-tools-biospecimens/biospecimens-biobanks/resources/best-practices/biospecimen-resources)) |
| Inventory system, withdrawal options, access review, agreements, manifests, retrieval, LN2 and equipment records | ISBER Best Practices: Recommendations for Repositories, 5th ed. (2023), International Society for Biological and Environmental Repositories |
| Vapor-phase temperature range | [IARC Technical Publication No. 44 (2017)](https://publications.iarc.who.int/Book-And-Report-Series/Iarc-Technical-Publications/Common-Minimum-Technical-Standards-And-Protocols-For-Biobanks-Dedicated-To-Cancer-Research-2017) |
| Audit trails | [21 CFR 11.10](https://www.ecfr.gov/current/title-21/chapter-I/subchapter-A/part-11) |
| Broad consent and refusal | [45 CFR 46.116](https://www.ecfr.gov/current/title-45/part-46/section-46.116) |
| De-identification, limited data sets, data use agreements | [45 CFR 164.514](https://www.ecfr.gov/current/title-45/part-164/section-164.514) |
| Shipment classification, Category B packaging, dry ice | [49 CFR 173.134](https://www.ecfr.gov/current/title-49/part-173/section-173.134), [173.199](https://www.ecfr.gov/current/title-49/part-173/section-173.199), [173.217](https://www.ecfr.gov/current/title-49/part-173/section-173.217) |
| Hazmat employee training | [49 CFR 172.704](https://www.ecfr.gov/current/title-49/part-172/section-172.704) |
| Assistant access protocol | [Model Context Protocol specification, revision 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/changelog) ([authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization), [tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)) |
| Assistant access authorization | [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707), [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207), [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728) |
