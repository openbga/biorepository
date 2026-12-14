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
| 6. Role dashboards | A dashboard for each role: the bench dashboard for technicians with the shared dashboard frame, the manager dashboard for managers and administrators, the repository status page for viewers, and a repository indicators page for managers | 6.1–6.3 built. 6.4 repository indicators in progress. |
| 8. Intake and inventory checks | Storing, retrieving, returning and relocating several specimens in one step; incoming shipments verified on receipt; random specimen location checks; quality control results on specimens | 8.1 built. 8.2–8.4 next, after 6.4. |
| Later | Monitoring ingest and alarms, requester accounts, billing, site-scoped permissions; multiple languages | Later. Monitoring and access items each when a repository needs it; languages planned without a date |
| Exploring | Standards exports (SPREC, MIABIS), electronic signatures, spatial storage maps | Not committed |

Technicians, managers and viewers each have a dashboard. Monthly indicators for managers are
next, followed by milestone 8 for work at intake and the bench. Other later items and the
exploring items need a demonstrated repository need or the dependencies described below.

The application is in English today. Multiple languages are planned without a date: the
interface, labels and reports, and notifications in the ten most widely spoken languages by
total speakers in the [Ethnologue 200, 2026 edition](https://www.ethnologue.com/insights/ethnologue200/)
(English, Mandarin Chinese, Hindi, Spanish, Standard Arabic, French, Bengali, Portuguese,
Indonesian and Urdu), with right-to-left layout for Arabic and Urdu.

The public [roadmap](../website/about/roadmap/index.html) carries the same order without dates.
Change it in the same increment when an area ships or the order changes.

### Milestone 6: role dashboards

Technicians start on the bench dashboard. Managers and administrators start on the manager
dashboard. Viewers start on Repository status. The links under each title open the other
dashboards available to that person's roles. A bookmark to the former combined dashboard
opens the person's current home. Repository indicators reports monthly figures from event
history for managers.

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

**Built.** Technicians land on this page. Managers and administrators can open it under the
title of their dashboard. Each dashboard has a direct link and enforces the
person’s roles on every request. Opening a dashboard leaves records and permissions unchanged.

- **Work at the bench.** Registered specimens awaiting storage, specimens checked out and
  approved disposals awaiting recording. The five longest current intervals out of storage
  show the specimen ID, the staff member who recorded the interval and its elapsed time.
  This includes returned specimens awaiting placement. There is no expected return time.
- **Decisions waiting for me.** Technicians who hold an individual disposal approval or request
  decision permission see the corresponding queue on their bench dashboard. The queue excludes
  their own requests under the same rules as the register.
- **Distribution and equipment.** Requests with allocations to pick, packed shipments awaiting
  dispatch, dispatched shipments awaiting receipt, and readings outside recorded limits without
  a covering excursion. Equipment queues show open excursions, LN2 vessels below their recorded
  low level, and maintenance or calibration overdue or due in the next 30 days.
- **My training.** The Training records filters **Mine** and **Overdue or due in 30 days**
  select the signed-in person’s assignments by due date and completed records by renewal date.
  The queue shows the earliest applicable date, including dates that have passed.
- **Storage and custody.** Staff announcements and the storage census stay visible. The specimen
  journey links to its underlying queues. Recently stored lists the five newest placement and
  check-in events with their recorded locations.

#### 6.2 Manager dashboard

**Built.** Managers and administrators start here. Both can open the bench dashboard.
Staff who also have the viewer role, including administrators, can open Repository status.

- **Decisions waiting for me.** Disposal approvals and specimen request decisions appear only
  for staff with the corresponding individual permission. Excursions and deviations use the
  same independent-review rules as their registers. Each queue gives the age of the oldest
  eligible request or submission.
- **Follow-ups.** Managers can find approved requests with no allocation currently allocated,
  picked or shipped, returns awaiting review and withdrawals needing follow-up.
- **Risk next.** Agreements with an expiry or reporting deadline in the register's 60-day
  window, current consent records in the Consented state expiring by day 60 (including past
  dates), overdue staff assignments and renewals, and overdue maintenance or calibration
  each link to their matching register. The horizons are display choices.
- **Storage capacity.** Up to five active units with installed positions are ranked by the
  fraction of positions free, lowest first. Occupied and blocked positions cannot be used.
  The census still shows units without installed positions. Each capacity row links to that
  unit's Free positions register. Monitoring available space follows ISBER Best Practices,
  5th ed., J8. The ranking and display are product choices.
- **Announcements and specimen journey.** Staff announcements and the storage census remain
  visible. Below the queues, each stage of the specimen journey links to its records.
  Repository indicators (6.4) is linked under the title.

#### 6.3 Repository status for viewers

**Built.** Viewers start here to see where records are waiting across the repository. Each
count opens the matching register. The dashboard has no workflow actions.

- **Work waiting.** Disposal requests awaiting approval, submitted specimen requests,
  excursions and deviations submitted for review, returns awaiting review, checked-out
  specimens and specimens on hold each show their count and the age of the oldest item.
  Resubmitted records use the current submission. A specimen with multiple active holds
  counts once and its age runs from the oldest active hold. Viewers with disposal approval
  permission also see the existing queue for pending requests made by another person.
- **Risk next.** Agreement and consent deadlines use the manager dashboard’s 60-day
  windows. Staff training assignments, renewals and maintenance use their recorded due
  dates. Equipment queues also show open excursions and LN2 vessels below their recorded
  low level.
- **Storage capacity.** The five active units with the smallest share of free positions
  open their Free positions registers. The ranking and census use the same calculation
  as the manager dashboard.

#### 6.4 Repository indicators for managers

**In progress.** The page, its period and totals, and indicators 1, 2, 4, 5 and 6 are built;
indicators 3 and 7 are next.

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
  4. Excursions: excursions opened in the month (when the record was opened, which can be
     later than the excursion started), and for excursions closed in the month the time from
     opening to the latest close; open excursions at month end (not closed: open or awaiting
     review). One reopened and not closed again has no close.
  5. Deviations: deviations created and closed in the month, the time from creation to the
     latest close for those closed, and open deviations at month end, on the same rules.
  6. Inventory accuracy: completed inventory audits in the month, distinct boxes audited,
     positions audited, and the share of audited positions recorded as missing, unexpected or
     mismatched (from the counts saved at completion; cancelled audits excluded); and allocations
     marked "Not found at its location" during picking in the month, by the pick time entered,
     each allocation once.
  7. Recipient-reported exceptions: items on receipts recorded in the month and the share with a
     receipt exception (missing, damaged, arrived thawed, does not match, other).
- **Drill-down.** Each month's count links to the list of the records behind it where the list
  can filter by that date range (adds date-range filters to the lists that lack them); the
  current month's link also stops at the moment the figures were calculated, so the list holds
  the records counted. A median or share is not a link, and neither is a count no list can
  reproduce: open at month end (the lists filter by today's status), boxes, positions and
  not-found picks.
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

### Milestone 8: intake and inventory checks

Material arrives in batches, is pulled for processing in batches and is checked against the
inventory by sampling. Today each placement, check-out, check-in and relocation is recorded on
one specimen's record; nothing records the arrival of a shipment from a collection site, its
condition or its discrepancies; inventory audits check one box at a time; and a specimen has
nowhere to keep a quality control result. The order follows daily use: storing and retrieving
several specimens is bench work every day, receipts come with every delivery, location checks
are periodic, and quality control results add a catalogue of their own. The items do not depend
on each other or on 6.4, so they can be built in parallel; 8.2 stores its specimens with the
existing placement forms, and with 8.1 once both exist.

Rules for every item in this milestone:

- **Roles.** The existing roles and permissions, unchanged. Admin, manager and technician act;
  viewers read and export. No role or permission is added.
- **The single action's rules apply to each specimen.** A batch is an ordinary event for each
  specimen it covers, with one time, actor and reason. Each specimen passes the check its single
  action already applies (status, holds, chronology, occupancy rechecked under the lock). The
  batch commits whole or not at all, and the form names each specimen that stopped it. At most
  200 specimens per batch, the existing operational bound.
- **Records, not judgments.** Arrival condition, location check results and quality control
  results are recorded as staff observe or declare them. The software does not judge fitness for
  use, reject material, apply acceptance criteria or place holds by itself.
- **Never overwrite.** Corrections add a version with a reason and keep the earlier one.
- **Privacy.** No donor information. A sender's own specimen references are free text with the
  usual warning against identifying text; participant codes stay coded. Attachments carry the
  same warning: only documents and images free of donor identifiers (the attachment rules check
  size and file type, not content). The demonstration uses synthetic files.
- **Presentation and help.** `docs/ui-standards.md` (the selection mechanism and bulk action bar
  for batches), page help for every changed page, and a changelog entry per item.
- **Leaves out** for the whole milestone: device integration (plate or rack scanners, instrument
  result files), email to senders or recipients, and acceptance criteria or limits the
  repository has not entered.

#### 8.1 Several specimens at once

**Built.** From the Specimens register (and, for Store, a committed import or a split), staff
store specimens in one box, print a pull list and check out the specimens they took, check them
back in and relocate stored specimens to another box, up to 200 at a time with one save. Each
specimen gets its own ordinary event.

- **Who and why.** Technicians storing a delivery or the aliquots of a split, pulling specimens
  for processing, putting them back and consolidating part-empty boxes. Staff can already give
  positions to the children of a split or the rows of a CSV import, and a specimen request's pick
  and put-back cover its allocated specimens together. Otherwise, placing a registered specimen,
  checking it out or in and moving it to another position are actions on one specimen at a time.
- **Store.** From the Specimens register (In storage: No), a committed import or a split's
  children, select up to 200 specimens without a position and choose an active box and an
  optional starting position. The form proposes the free, unblocked positions in the box's fill
  order; staff can change any proposed position before saving. If the box has fewer free
  positions than selected specimens, the form says how many fit. Nothing is reserved before the
  save.
- **Retrieve.** Select stored specimens and print the proposed pull before retrieval: a pull list
  (PDF, sorted by location like the pick list). Generating the PDF is audited; it records no
  specimen movement. After the pull, staff confirm each selected specimen they physically took,
  then record one check-out for the confirmed specimens: the person taking them, the destination
  and the reason. If a selected specimen was not found, the form names it and saves nothing;
  staff follow it up and record the check-out again with the specimens they confirmed.
  Ineligible rows are disabled with the reason, such as a use hold or an open check-out. Picking
  for a specimen request stays in its existing workflow.
- **Return and relocate.** Check in selected checked-out specimens into a box in its fill order,
  answering the observed-thaw question for each specimen (a "same answer for all" control is
  allowed). Relocate selected stored specimens into another box the same way, for consolidation.
- **Basis.** ISBER Best Practices, 5th ed., I3.1, p. 133 (assign space for incoming specimens;
  efficiently document the movement of large numbers of specimens); J7.1–J7.2, pp. 162–163 (a
  requisition before retrieval, speed when retrieving frozen material, confirming that every
  requisitioned specimen was pulled and locating or documenting any that are missing); J8,
  p. 164 (consolidating specimens into empty slots and updating their locations).
- **Done means.** On the demonstration, a technician stores the specimens waiting on the bench
  dashboard's "Registered, not stored" queue into one box in fill order with one save, prints a
  pull list for three, confirms them and checks them out, checks them back in and relocates them
  to a second box. Tests show that two batches claiming the same position cannot both succeed,
  that one ineligible specimen or one specimen not found saves nothing and is named, and that
  every specimen's custody history shows its own event.
- **Leaves out** reserving positions ahead of a delivery (it needs a reservation record and rules
  for releasing it), a batch spanning several boxes, batch disposal requests and holds, and
  choosing the box automatically.

#### 8.2 Incoming shipments

- **Who and why.** Technicians receiving material from a collection site or another repository
  record what arrived, in what state and how it differs from the sender's list, and can send the
  sender a copy. Today an import keeps its file name and each row's key, but nothing records the
  delivery itself, its condition or its verification.
- **Receipt.** An operating role records an incoming shipment: the sending institution (from the
  Institutions catalogue), the sender's reference, when it was received (exact time with UTC
  offset) and by whom, courier and tracking number, packages expected and received, specimens
  expected on the sender's manifest and specimens received, package and container condition,
  refrigerant on arrival, a temperature or logger note and attachments (the sender's manifest,
  photographs) under the existing attachment rules. Arrival time, the receiver, condition,
  refrigerant, the temperature note and the attachment rules follow the receipt staff transcribe
  for an outgoing shipment. The sender, courier, tracking number and the expected and received
  counts are new on a receipt, because an incoming delivery has no outgoing shipment record.
- **Verification.** Staff check the containers and specimen labels against the sender's manifest
  and record the verification, who made it and when. Every difference found is recorded as a
  discrepancy.
- **Specimens.** Registering a specimen or committing an import can name an open incoming
  shipment. The shipment lists the specimens registered from it beside the counts expected and
  received, and each specimen record shows the shipment it arrived in.
- **Discrepancies.** Each discrepancy has a kind (missing; not on the manifest, for a specimen
  the manifest does not list; does not match the manifest, for any other mismatch including a
  label; damaged; arrived thawed; other), the sender's reference or the registered specimen, and
  a note. Each is resolved with a reason. A shipment stays open until staff record the
  verification and resolve every discrepancy; then staff close it. Staff can hold affected
  specimens with the existing holds; nothing is held automatically.
- **Verification report.** A PDF built from the record for the sender: received date and time,
  tracking number, counts, condition, the verification and who made it, discrepancies and
  resolutions, without participant codes. Generating the PDF is audited; nothing is emailed, and
  staff send it to the sender through their usual channel. A manager corrects a receipt by adding
  a version with a reason; the earlier version and its verification stay in history. If the
  correction changes anything staff verified, such as a count or the sender's manifest, the
  corrected version is unverified and a closed receipt reopens: staff verify the corrected facts
  and resolve any new discrepancy before the receipt closes or its report is generated.
- **Register.** Incoming shipments filter by status, institution and received date, and export
  their register columns to CSV.
- **Basis.** ISBER Best Practices, 5th ed., J6, p. 162 (a Shipment Verification Report kept by
  the receiver, with receipt time, tracking number, package and container condition, refrigerant
  condition, confirmation that the container count and the specimens match the manifest,
  discrepancies and resolutions, and the person recording; a copy to the shipper); NCI Best
  Practices for Biospecimen Resources, 4th ed., C.2.10.2.2, p. 56 (a shipping log for shipments
  to and from the resource with source, date received, number received and condition on arrival;
  verifying labels and accompanying documents against the packing list; documenting
  discrepancies, damage or condition deviations and reporting them to the sender immediately).
- **Done means.** The demonstration seeds one closed receipt, set up in order: receipt, specimens
  linked as they were registered, verification, a resolved discrepancy. There a technician
  records a receipt against the synthetic manifest of the waiting partner-site import, links the
  import when committing it, records the verification and a missing specimen, resolves the
  discrepancy with a reason, closes the receipt and prints the report. Tests cover linking at
  registration and import, refusing to close without a recorded verification or with an
  unresolved discrepancy, corrections by version (a correction to a verified count reopens the
  receipt, and closing and the report are refused until the corrected version is verified) and the
  report's content.
- **Leaves out** matching an electronic manifest from the sender specimen by specimen (its format
  needs a real sending site), a designated quarantine storage type, rejecting material and courier
  tracking look-ups.

#### 8.3 Random location checks

- **Who and why.** Staff confirm that specimens are where the inventory says, by checking a
  random sample across storage rather than one whole box. Box inventory audits stay as they are.
- **Create.** An operating role chooses how many specimens to check (1 to 200) and optionally the
  storage units and an earliest registration date, for example to sample material added since the
  last check. The system draws that many specimens at random from those currently stored in scope
  and freezes each one's expected location, with the scope and the number of specimens it drew
  from. Staff cannot choose or swap the specimens. A list sorted by location can be printed to
  take to the freezers.
- **Record.** For each specimen: found at its position with a matching label, found at another
  position (record where), not found, or label unreadable or not matching. Every discrepancy needs
  an explanation. All results are submitted together, as for box audits. At completion the
  expected locations are rechecked under the storage lock. If a change recorded since the draw
  affects a sampled specimen's expected location (the specimen moved, was checked out or disposed
  of, or its box or a container above it moved, even away and back), the form names the affected
  specimens; staff cancel the check and start a new one. The cancelled check keeps its draw.
- **Effect.** Completing a check changes no location or stock. Corrections use the ordinary
  custody workflows, and a deviation can link to the check. The register exports its columns to
  CSV.
- **Basis.** ISBER Best Practices, 5th ed., I3.1, p. 133 (a best practice: a randomly generated
  specimen list physically checked on a subset of stored specimens periodically) and J8, p. 164
  (random sampling of different storage units at different times, one of the auditing options);
  NCI Best Practices, 4th ed., C.6.5.3, p. 69 (random quality control checks of physical
  location, with documented corrective action) and C.3.2, p. 58 (internal audit that a specimen
  is where it is purported to be, with the appropriate labels).
- **Done means.** On the demonstration, a manager creates a check that draws ten specimens from
  the combined pool of two units, and a technician completes it with one specimen not found and
  explained. Tests show the draw uses only currently stored specimens in scope, that the frozen
  list does not change when a specimen later moves, that completion is refused and names the
  specimens after a move of a container above their box and after a box is moved away and back
  with a backdated time, and that completion changes no inventory.
- **Leaves out** a sampling rate or schedule (the repository sets its own), reminders, volume
  checks, and changing 6.4's inventory accuracy indicator, which counts box audits.

#### 8.4 Quality control results

- **Who and why.** Staff record measurements such as DNA concentration and A260/A280 after
  extraction, RNA integrity, a hemolysis grade at processing or viability after thawing, so the
  people allocating specimens to a request can see them.
- **Tests.** Administrators and managers define quality control tests as catalogue entries: code,
  name and either a numeric result with the unit and decimal places the repository enters (a ratio
  or index says it has no unit) or a choice from values the repository lists.
- **Results.** An operating role records a result on a specimen: the test, the value as entered
  (exact decimal and the entered text, never a binary float), when it was measured, the method or
  instrument, who performed it or the external laboratory and its reference, and a note. Each
  result keeps the unit or the listed choice as recorded, so a later catalogue correction does
  not change it. A result belongs to the specimen measured; aliquots and derivatives do not
  inherit it (a product choice for every specimen type). A manager corrects or withdraws a result
  with a reason, keeping the earlier version.
- **Where it shows.** The specimen record lists the latest result per test with its history. A
  Quality control results register filters by test, specimen type, measurement date and numeric
  range (within a selected test and unit), and exports to CSV. When allocating to a request, each
  candidate shows its latest results beside the remaining stock already shown. Results are shown,
  not gated.
- **Basis.** ISBER Best Practices, 5th ed., D3.5, p. 73 (quality control reviews against
  documented criteria predefined for the intended use by the repository, the end user or both;
  recommended before distribution for research, with accessioning, the retention period and a
  storage deviation as other possible review points), D3.5.1, p. 74 (aliquot-specific quality
  control for heterogeneous solid tissue), D3.5.6, p. 76 (nucleic acid concentration, purity and
  integrity) and J5, p. 161 (non-conformities such as hemolysis recorded at processing); NCI Best
  Practices, 4th ed., C.3.3.1, p. 60 (document in-house quality control test results in quality
  records).
- **Done means.** The demonstration defines a few tests and records results on its DNA extracts
  and plasma, and shows a recorded plasma result on an eligible candidate for the seeded approved
  request awaiting allocation, with its eligibility and remaining stock unchanged.
  Tests cover exact decimals with their unit, a result keeping its unit or choice after a
  catalogue correction, corrections by version, no inheritance by children and the allocation
  view.
- **Leaves out** acceptance criteria and pass or fail flags, blocking allocation, certificates of
  analysis, quality control results on the manifest (a working default above), and importing
  results from a file.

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
recovery ownership; MFA enforcement and account recovery; and its own validation of the system
for its intended use.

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
| 2026-12-13 | The product is for laboratories anywhere and its presentation names no country market; multiple languages join the roadmap as planned work | Confirmed |

## Evidence and limits

- Read directly on 2026-12-13 for milestone 8: ISBER Best Practices: Recommendations for
  Repositories, 5th ed. (2023; international guidance for repositories of every kind),
  introduction, I3 introduction, I3.1, J5 (end), J6, J7.1–J7.2, J8, D3.5, D3.5.1–D3.5.3 and
  D3.5.6, in the
  [PDF copy linked under spatial storage maps](https://cdn.ymaws.com/www.isber.org/resource/resmgr/best_practices/isberbestpracticeseng-5thedi.pdf);
  NCI Best Practices for Biospecimen Resources, 4th ed. (January 2026; United States, for
  resources that manage human specimens), A.1–A.2, C.2.10.2.2, C.3.2, the C.3.3.1 bullets on
  shipping and receiving and on in-house laboratory tests, and C.6.5.1–C.6.5.5. ISBER calls its
  guidance discretionary and NCI calls its implementation voluntary. Batch sizes, the
  confirmation before a batch check-out, the fields and verification of an incoming receipt, the
  draw of a location check and the form of quality control results are product choices
  consistent with them.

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
