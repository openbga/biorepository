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
| Staff-only access | No requester or investigator accounts and no billing. Staff enter and decide requests. Staff can choose a daily summary. Requesters and recipients receive no email |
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
| Labels | Code 128 by default or Data Matrix, one specimen ID or location code per label. Stock 50.8 × 25.4 mm unless the deployment sets `SPECIMEN_LABEL_STOCK`; not yet read with a physical scanner |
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
| 6. Role dashboards | A dashboard for each role: the bench dashboard for technicians with the shared dashboard frame, the manager dashboard for managers and administrators, the repository status page for viewers, and a repository indicators page for managers | Built on the development branch |
| 8. Intake and inventory checks | Storing, retrieving, returning and relocating several specimens in one step; incoming shipments verified on receipt; random specimen location checks; quality control results on specimens | Built on the development branch |
| 9. Identifying and describing specimens | Other identifiers on a specimen, such as a barcode already on the tube or the sender's number, and lookup by them; collection and processing details from catalogues the repository manages; barcode labels for boxes, racks and shelves; participants and consent records from a CSV file | Built on the development branch |
| 10. Retention, use after shipment and emergencies | Recorded retention reviews of collections with a next review date, and disposal reason categories; reports from recipients and the end of use of shipped material; moving a storage unit's racks and shelves to another unit in one step and returning them, with a CSV of the original and return slots | Built on the development branch |
| 11. Processing and existing inventories | Splitting several specimens into aliquots or derivatives in one step; bringing in an existing inventory with its aliquots and derivatives linked to their parents, with totals and validated rows to compare against the earlier system; a registration receipt mapping each committed source row to its specimen ID; the validation problems of a failed import as a CSV | Built on the development branch |
| 12. Two-dimensional labels and rack scans | Data Matrix labels for specimens and locations; storing and checking in the tubes of a scanned rack from a scan file; tube codes accepted in box audits | Built on the development branch |
| 13. Fields the repository defines | Staff record repository-defined fields at registration or on the specimen record (13.1), import values, filter the register and export matches (13.2). | Built on the development branch |
| 14. Connecting other systems and people | Personal access tokens and a read-only specimen look-up; read-only specimen and box lists with a published description; sign-in through an institution's OpenID Connect provider; an optional daily email of waiting work | Built on the development branch |
| 15. Saved searches and study visits | Saved and shared searches on the Specimens register, planned visits at registration and import, expected and received counts by participant and visit, filters for participants with all visits complete, differences from plan and specimens without a study visit, and study and visit codes on the register and in its CSV | Built on the development branch |
| 15.13. Specimens without a participant | Find and export specimens without a participant code to reconcile visit counts | Next |
| Later | Monitoring ingest and alarms, requester accounts, billing, site-scoped permissions; multiple languages; specimen data for recipients | Later. Monitoring and access items each when a repository needs it; languages planned without a date; specimen data for recipients after the project owner decides what data leaves with a shipment |
| Exploring | Standards exports (SPREC, MIABIS), electronic signatures, spatial storage maps, instrument file formats and automated stores, collection kits | Not committed |

Later and exploring items depend on a demonstrated repository need or the dependencies
described below.

Milestones 12 to 15 follow 11, in the order a repository evaluating the product meets the
gaps. In the first hour it prints a label and fills a box: tubes for ultra-low and liquid
nitrogen storage often carry a two-dimensional code, and racks of them are read whole, so
labels and rack scans come first (12). Next the repository finds that a descriptor its studies
need has no field (13). Connecting the product to the institution's other systems and sign-in,
and telling people about waiting work, matter once it holds real records (14). Saved searches
and study visits serve repositories that run longitudinal studies (15). Within each milestone
the smaller, self-contained item comes first, and every item is useful on its own.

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

**Built.** All seven indicators, with their drill-downs to the registers.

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
     correction (a correction changes the destination or custodians, never the kind or time, so
     the event counts once, in its own month). A specimen counts once per column however many
     such events it has. Aliquots and derivatives are counted with primaries and shown
     separately.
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
  7. Recipient-reported exceptions: items on receipts recorded for shipments received in the
     month (by the received time on the receipt) and the share with a receipt exception
     (missing, damaged, arrived thawed, does not match, other). A corrected receipt counts once,
     as last corrected.
- **Drill-down.** Each month's count links to the list of the records behind it where the list
  can filter by that date range (adds date-range filters to the lists that lack them); the
  current month's link also stops at the moment the figures were calculated, so the list holds
  the records counted. A median or share is not a link, and neither is a count no list can
  reproduce: open at month end (the lists filter by today's status), boxes, positions,
  not-found picks and the receipt figures (no list holds receipt items). Specimen flow opens the
  Specimens register through its custody event and lineage filters. Every specimen-flow link,
  including the two totals, limits results to events recorded by the calculation time.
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

Staff can verify a delivery against its manifest, link registered specimens and keep a record
of discrepancies and their resolution. They can store, check out, check in and move batches of
specimens, check a random selection against the inventory and see a specimen’s recorded quality
control results during allocation.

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
  for processing, putting them back and consolidating part-empty boxes. Staff can assign
  positions to the children of a split or the rows of a CSV import. Picking and putting back
  allocated specimens stays with the specimen request.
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

**Built.** Staff record an incoming shipment's receipt, name it when registering specimens or
committing an import, verify it against the sender's manifest, record and resolve each
discrepancy, and close it; managers correct a receipt by adding a version with a reason. A closed
shipment prints a verification report for the sender. The register filters by status, sending
institution and received date, and exports to CSV.

- **Who and why.** Technicians receiving material from a collection site or another repository
  record what arrived, in what state and how it differs from the sender's list, and can send the
  sender a copy. The receipt describes the delivery and its verification. A linked import
  retains the original file name and each row's key.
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

**Built.** Administrators and managers define quality control tests under Setup; staff record
results on a specimen's record, where managers correct or withdraw them by version. The Quality
control results register filters by test, specimen type, measurement date and a value range
within one numeric test and unit, and exports to CSV. Allocation candidates show each
specimen's latest result per test beside its stock, without changing which can be allocated.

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

### Milestone 9: identifying and describing specimens

A tube can arrive with a barcode or the sending site's own number. Staff can record those
values at registration or import and use them to find the specimen. Staff can also record
collection and processing details, search by method, additive or visit and check the details
when allocating specimens. A location label opens the storage record when staff scan its code.
Managers can import coded participants before registering specimens, then import the first
consent decisions for a study with a record of each decision's source.

Rules for every item in this milestone:

- **Roles.** The existing roles and permissions, unchanged. Catalogues are managed by admin and
  manager, as the specimen catalogues are today.
- **Catalogues, not code.** Identifier kinds, collection methods, additives and processing
  methods are catalogue entries with a code and a name, change history and CSV export. An entry a
  specimen uses keeps its code. The product ships none; the demonstration seeds a few.
- **The specimen ID stays the identifier.** Labels, pick lists, pull lists and manifests keep
  printing the specimen ID as they do today. Nothing in this milestone changes an ID or gives it
  a meaning.
- **Never overwrite.** Corrections add a record with a reason and keep the earlier value.
- **Privacy.** No donor information. An identifier from another organization, a visit label and
  a procedure reference are text staff type or import, with the usual warning against identifying
  text: an identifier derived from a name, a record number or a birth date must not be entered.
  The product cannot check what a text contains. The demonstration uses synthetic values.
- **Presentation and help.** `docs/ui-standards.md`, page help for every changed page, and a
  changelog entry per item.
- **Leaves out** for the whole milestone: device integration (plate or rack scanners, label
  printers driven directly), RFID, coded standards such as SPREC (an exploring item), and clinical
  or donor data.

#### 9.1 Other identifiers on a specimen

- **Who and why.** Technicians receiving tubes that already carry a barcode, or the sending
  site's own number, and anyone who has to find a specimen from the number on a sender's list.
  A row key still identifies a line within an import. Only a recorded specimen ID or current
  identifier can find a specimen in the top bar.
- **Kinds.** Administrators and managers define identifier kinds, for example a container
  barcode and a sender's identifier, and say for each kind whether two specimens may carry the
  same value.
- **Record.** An operating role adds identifiers at registration, through new optional columns
  of the specimen import and on the specimen record: the kind and the value as printed (up to 80
  characters, outer whitespace trimmed, compared exactly). A specimen can carry one current
  identifier per kind. The import uses the same `identifier_CODE` headers as the specimen export,
  with the active kind's exact code. A manager ends an identifier with a reason, for example
  after material moves to another tube. The ended identifier stays in the record's history. Where a kind requires unique values, the
  database refuses a second specimen with the same current value. Aliquots and derivatives do not
  inherit identifiers, because each is in a container of its own; the split form accepts one for
  each child.
- **Find.** The top bar tries the specimen ID first and then the current identifiers of every
  kind. One match opens the record; several open the Specimens register with those specimens
  listed. The register search covers identifiers, an optional column shows them and the CSV
  export appends them.
- **Basis.** ISBER Best Practices, 5th ed., J3.1.1, p. 147 (identifiers integrated in the
  container, such as 2D codes imprinted on it), J3.1.2.1, p. 148 (pre-coded containers favoured
  over adhesive labels at ultra-low temperatures) and J3.1.3.1, p. 149 (loaned, legacy and
  external specimens keep clear traceability to their historic references, and repositories
  should consider whether their systems can take in identifiers that come from other
  organizations); NCI Best Practices,
  4th ed., C.6.2.3, p. 66 (tracking includes cross-referencing multiple, pre-existing or external
  physical identifiers, such as barcodes with non-identifying information).
- **Done means.** The demonstration seeds two kinds, a container barcode on its DNA extracts and
  a sender's identifier on its partner-site specimens. There a technician types a container
  barcode in the top bar and lands on the record, registers a specimen with a sender's
  identifier and imports a file with both columns; a manager ends an identifier with a reason.
  Tests cover two saves claiming the same value of a unique kind, the specimen ID taking
  precedence in the lookup, several matches, no inheritance by children, an ended identifier
  found in history but not by the lookup, and import errors that name the row and column.
- **Leaves out** printing another identifier on labels, pick lists or manifests (their contents
  are working defaults above), accepting another identifier in box audits, location checks and
  pull confirmation, reading plate or rack scanner files, and changing a specimen ID.

#### 9.2 Collection and processing details

- **Who and why.** Staff registering specimens, and the people who later choose specimens for a
  request, need to know how a specimen was obtained and handled: whether plasma came from an EDTA
  or a citrate tube, which procedure it was processed under, which study visit it belongs to.
  A collection groups specimens and a visit label records the occasion. The specimen keeps
  its own details alongside the recorded times. A split retains the Procedure entered at the
  time of the split in the parent’s history.
- **Catalogues.** Administrators and managers define collection methods (for example
  venipuncture or mid-stream urine), additives and preservatives (EDTA, sodium citrate, none) and
  processing methods (double centrifugation, column extraction).
- **On the specimen.** Five optional details: collection method, additive or preservative,
  processing method, a procedure reference (the repository's own procedure number and version as
  text, up to 160 characters like the split's Procedure; the document stays wherever the
  repository controls its documents) and a visit label (up to 40 characters, such as "Baseline"
  or "Month 6"). They are entered at registration and through new optional import columns,
  which take catalogue codes. A manager corrects them through Correct specimen with a reason.
- **Splits.** The split form keeps its existing Procedure field, which stays the derivation's
  procedure; no second procedure field is added. Each child gets one procedure reference,
  stored when the split is saved: the split's Procedure when one was entered, otherwise the
  parent's procedure reference. The specimen record shows that value for an aliquot or
  derivative, and a correction changes only that child. Aliquots take the other four details
  from their parent. For derivatives the split form also asks for the processing method, and
  the children take the collection method, additive and visit from the parent.
- **Where it shows.** The specimen record, with the time from collection to the start of
  processing computed from the recorded times and no limit applied. The Specimens register
  filters by collection method, additive, processing method and visit, shows them as optional
  columns and exports them. When allocating to a request, each candidate shows them beside the
  remaining stock. These details have no effect on eligibility or the stock count.
- **Basis.** ISBER Best Practices, 5th ed., I3.2, pp. 133–134 (descriptors to track include the
  collection procedure, processing information and preservative or fixative methods, preferably
  from predetermined pick-lists rather than free text), I3.7.3, pp. 138–139 (visit number and
  processing details with a link to the procedure, among the data that keep a specimen usable
  elsewhere) and J5, p. 161 (a delay before centrifugation as a non-conformity worth recording);
  NCI Best Practices, 4th ed., C.2.4.1.2, pp. 47–49 (the method of collection, the collection
  container and its additives, and processing steps affect what can be measured and warrant
  documentation) and C.6.2.1, p. 65 (it refers to SPREC for the key steps and parameters that
  should be recorded and recommends standard terminology; 9.2 records a subset as catalogue
  entries that a repository can align with a standard).
- **Done means.** The demonstration defines a few entries in each catalogue and its plasma and
  serum carry them. There a technician registers plasma collected in an EDTA tube at a named
  visit and imports a file with the new columns; a manager corrects an additive with a reason;
  the register is filtered by additive and exported; an allocation shows the details on its
  candidates. Tests cover an unknown code named by row and column, what aliquots and derivatives
  take from the parent, a child's procedure reference coming from the split's Procedure when one
  was entered and from the parent's otherwise, a correction keeping the earlier value, and the
  CSV columns.
- **Leaves out** SPREC and other coded standards (see Exploring), centrifugation speed,
  temperature and duration as fields of their own, tissue-specific details such as ischemia times
  and fixation, limits or flags on any interval, details a repository defines for itself (custom
  fields), clinical or donor data, and storing procedure documents.

#### 9.3 Box and rack labels

- **Who and why.** Technicians at the freezer confirm they hold the right box or rack by scanning
  it. Location codes appear on screen and in CSV exports. Staff can print them from a record
  or a register and open a record from the top bar.
- **Print.** From a box, rack, shelf or storage unit record, and for up to 200 selected rows of
  the Boxes and the Racks and shelves registers, any role prints a PDF with one label per page:
  the location's code as text and as the symbol selected in the preview (see 12.1). Specimen
  and location labels share their stock. A printable code has 1 to 32 printable ASCII characters.
  A location code may be up to 40 characters. If its symbol or text exceeds the configured stock,
  the preview names the code and gives the dimensions it needs. One failure blocks the whole
  download. Each download records the codes, count, stock, template version and symbol.
- **Find.** After the specimen ID and current other identifiers, the top bar checks the
  entered value against box, rack, shelf and storage unit codes. A match opens the record.
  A box opens on its grid. If several kinds of location share a code, the matches are listed.
- **Basis.** ISBER Best Practices, 5th ed., I3.1, p. 133 (each storage unit, shelf, rack and box
  is uniquely identified, and these components should have barcodes or another identifier for
  location management) and J3.1.2.1, p. 148 (barcodes also track containers and racks that hold
  several specimens).
- **Done means.** On the demonstration, a technician prints labels for the boxes of one rack and
  types a box code in the top bar to open its grid. Tests cover the label's content, the limit of
  200, the audit entry, a code that does not fit the stock or is longer than 32 characters
  refused and named with nothing printed, the specimen ID taking precedence in the lookup and a
  code shared by two kinds of location.
- **Leaves out** 2D codes, labels for single positions, a label stock per kind of location,
  scanning inside the forms whose location pickers already search by code, and reading the
  barcodes with a physical scanner, which the project has not done for specimen labels either.

#### 9.4 Participants and consent records from a file

- **Who and why.** Managers taking in a cohort from a collection site receive a list of coded
  participants and their consent decisions. The specimen import requires existing participant
  codes. Under a study whose basis is individual records, material without a consent record
  cannot be requested, allocated or sent. Two files let managers check the cohort before
  recording codes and decisions.
- **Participants file.** An administrator or manager uploads a CSV with one column,
  `participant_code`. Validation creates nothing and reports every row that is not a valid code;
  a code that already exists is reported as present and is not an error. Committing creates the
  new codes together or none of them.
- **Consent file.** An administrator or manager uploads a CSV with the participant code, study
  code, consent form code and version, decision, date of the decision, expiry, who decided, how
  it was documented, where the original is filed, restrictions, and one column for each scope
  category the form asks. Each row passes the checks of Record consent: an active form version of
  that study, every category answered for a consent and none for a refusal, a date not in the
  future and an expiry not before the decision. A participant who already has a consent record in
  that study is an error; a change of scope stays a single record entered with its own reason.
  The file takes one reason, kept on every record with the file name and row. Committing creates
  every record or none, in one transaction, each with its own audit entry, and takes the same lock
  as single entry. Limits follow the specimen import: 1,000 rows and 2 MiB, a validation that
  expires after 24 hours and commits once.
- **After the commit.** The import lists each row beside the participant or consent record it
  created. A register of these imports filters by kind and file name and exports its columns.
- **Basis.** ISBER Best Practices, 5th ed., I3 introduction, p. 132 (consent tracking as a
  critical component of specimen tracking), I3.1, p. 133 (an inventory system should facilitate
  bulk upload of information, for example from a spreadsheet) and I3.7.1, p. 137 (re-entering
  data by hand introduces errors and costs staff time); NCI Best Practices, 4th ed., B.8.1.3,
  p. 24 (systems should ensure that research use is consistent with each participant's consent,
  including knowing when it was revoked).
- **Done means.** On the demonstration, a manager commits a synthetic file of twenty new
  participant codes, a technician imports specimens for them with the existing specimen import,
  and the manager commits their consent file under a study with individual records, one row a
  refusal. A specimen of a consenting participant then appears among the candidates of a request
  and the refusing participant's does not. Tests cover a row naming an unknown study, form
  version or category, an unanswered category, a participant with an existing record, all or
  nothing on commit, the reason and file row kept on each record, and that a technician cannot
  upload either file.
- **Leaves out** withdrawals and corrections from a file (each stays a reasoned single record),
  creating participants from the specimen import, any column for a name, contact, record number
  or birth date, scanned consent forms, and a connection to a consent or clinical system.

### Milestone 10: retention, use after shipment and emergencies

Managers can record collection reviews and follow up on the next date they set. Staff can
group disposal requests by reason while keeping each written explanation. An agreement shows
reports received and the next reporting date. Shipment records show what the recipient
reported for each item and which items still need an answer. A storage transfer records the
racks and shelves moved out of a unit and the return of each one.

Rules for every item in this milestone:

- **Roles and second persons.** The existing roles and permissions, unchanged. Disposal is still
  requested, approved and recorded one specimen at a time, approval stays the per-person
  permission and nobody approves their own request.
- **The single action's rules apply to each record.** As in milestone 8: where 10.2 or 10.3 acts
  on several items or containers, each passes the checks its single action applies, rechecked
  under the lock; the step commits whole or not at all and the form names what stopped it. At
  most 200 per step.
- **Dates and criteria belong to the repository.** No retention period, review interval or
  reporting interval is built in. The product shows the dates the repository entered, with the
  dashboards' existing 60-day display horizon, and labels nothing late against a rule of its own.
- **Records, not judgments.** A review outcome, a recipient's report and an end of use are
  recorded as staff decide or receive them. Nothing is disposed of, held, moved or recalled
  automatically.
- **Never overwrite.** Corrections add a version with a reason. No record is deleted.
- **Privacy.** No donor information. Attachments follow the existing rules and warning.
- **Presentation and help.** `docs/ui-standards.md`, page help for every changed page, and a
  changelog entry per item.
- **Leaves out** for the whole milestone: email and other notifications, accounts for recipients,
  and alarms from storage monitors (later items).

#### 10.1 Retention reviews and disposal reasons

- **Who and why.** Managers reviewing whether a collection still meets the repository's criteria
  for keeping it, and anyone who later needs to know why specimens were disposed of. The
  Record retention page describes electronic records. Staff review specimen retention from
  Collections. Disposal requests keep the original category alongside the free-text reason.
- **Retention review.** On a collection, a manager records a review: its date, the outcome as
  the repository decided it (retain; dispose of some or all; transfer some or all), a note and an
  optional date for the next review. Reviews are appended, and the collection shows the latest
  one and the next date. The latest review date governs. For ties, the last review entered
  governs and a correction retains its original order. The Collections register filters by a
  review due, and the manager
  dashboard lists collections whose next review falls within 60 days or has passed. A review
  changes no specimen and files no request; staff dispose of selected specimens through the
  existing disposal workflow, one specimen at a time.
- **Reason categories.** Administrators and managers define disposal reason categories as
  catalogue entries with a code and a name, change history and CSV export (for example retention
  period ended, quality compromised, consent withdrawn, container empty or damaged). The product
  ships none; the demonstration seeds a few. The Request disposal form offers an optional
  category beside the reason, and the request keeps the category as it was chosen. Earlier
  requests, and those a withdrawal with a destruction instruction files, show none. The Disposal
  requests register filters by category, shows it as a column and exports it.
- **Basis.** ISBER Best Practices, 5th ed., K4.1, p. 171 (selective or wholesale disposal when
  specimens have fulfilled their purpose or retention time) and K4.3, pp. 172–173 (document each
  disposal and its reason, which can indicate areas needing improvement; best practices:
  regularly scheduled reviews of the inventory against the criteria for continued retention, and
  monitoring disposal due to compromised quality); NCI Best Practices, 4th ed., B.8.1.4, p. 24
  (planned depletion is documented and follows policy, including when specimens have fulfilled
  their purpose) and B.12.1.4, p. 33 (culling specimens of unknown provenance or poor quality).
- **Done means.** The demonstration seeds the categories and a collection with a review due.
  There a manager records a review with the outcome to dispose of some specimens and a next
  date more than 60 days ahead, so the dashboard queue no longer lists the collection; a technician requests disposal of
  one of its specimens with a category, and a second person approves it as today; the Disposal
  requests register is filtered by that category and exported. Tests cover reviews appended with
  the earlier ones kept, a review changing no specimen, the queue's count matching the register
  it opens, a category kept on the request after a catalogue correction, requests without a
  category, and the category in the CSV.
- **Leaves out** disposal requests and decisions for several specimens in one step, which 8.1
  also leaves out (an open question for the project owner, not planned work), holds for several
  specimens, retention periods and rules that calculate a date, choosing specimens
  automatically, deleting any record, the transfer of a whole collection to a new custodian as a
  workflow of its own (shipments under an agreement carry up to 200 specimens today), and
  disposal figures by category on Repository indicators.

#### 10.2 Recipient reports and end of use

- **Who and why.** Managers following up what an agreement asks of the recipient: reports on
  use, publications that acknowledge the repository, and the return or destruction of surplus
  material. The report belongs with the agreement. Each shipped item needs its own outcome,
  even when one answer from the recipient covers several items.
- **Reports received.** On an executed agreement, a manager records a report: the date received,
  its kind (use report, publication, data returned, other), the period it covers, a reference (a
  citation, a DOI or where it is filed), a note and attachments. In the same step the manager
  sets the next reporting date or clears it, with the earlier date kept in the agreement's
  history. A report is corrected by a new version.
- **End of use.** For a dispatched shipment, an operating role records what the recipient
  reported for each item: used up, destroyed by the recipient, or retained under the agreement,
  with the date reported, who reported it, a reference and an attachment such as a destruction
  attestation. Up to 200 items of a shipment take the same answer in one step. The specimen stays
  distributed; its record shows the end of use.
- **What already counts.** Nothing is entered twice. A recorded return counts as the end of use
  for that item. A withdrawal follow-up "Destruction confirmed by recipient" counts as destroyed
  by the recipient for the withdrawn participant's items in that shipment from the collections
  linked to the withdrawn consent's study by the time the confirmation was recorded, including
  former links. Those items link to the follow-up as their end of use. The form lists them as
  already recorded rather than offering them. A follow-up "Material returned" ends use only once
  the return itself is recorded, and the other follow-up actions end nothing. Follow-ups stay
  where they are recorded today and are not copied.
- **Follow-up.** The manager dashboard lists agreements that have expired or been terminated
  with shipped specimens that have no end of use recorded, and links to those shipments. Each
  shipment stays with the agreement in force at dispatch even if staff subsequently link the
  request to another agreement. A register of reports filters by kind, agreement and date received and exports its columns, so
  publications can be counted.
- **Basis.** ISBER Best Practices, 5th ed., K2.3, p. 169 (repositories may require reports on
  use and set a date for returned data, and should have a mechanism to follow up when the
  deadline is reached), K3.1, pp. 170–171 (agreements address feedback to the provider, such as
  publications and reports, and the final destination of surplus specimens: return or attested
  disposal) and K4.3, p. 172 (document the final destination of specimens); NCI Best Practices,
  4th ed., B.9.1, pp. 27–28 (agreements may address the return or destruction of unused
  specimens and annual reporting on use), B.8.1.5, p. 25 (acknowledgement in publications) and
  C.1.6.3, p. 41 (publications among the measures resources use to assess themselves).
- **Done means.** On the demonstration, a manager records a use report on the agreement with a
  reporting date due and sets the next date, so the dashboard queue no longer lists it; records a
  publication; and records the end of use for the items of the received shipment, one of them
  destroyed with an attestation attached. The seed includes an ended agreement whose shipped
  specimens appear in the follow-up queue until their end of use is recorded. Tests cover the
  reporting date's history, corrections by version, a returned item and an item covered by a
  "Destruction confirmed by recipient" follow-up each needing no second entry and absent from the
  follow-up queue, a "Material returned" follow-up without a recorded return leaving the item in
  the queue, the queue's count matching the register it opens, and that an end of use changes no
  specimen status.
- **Leaves out** reminders by email and recipient accounts (later items), interpreting an
  agreement or judging whether a report satisfies it, recalling material, storing returned data
  as data (a reference and an attachment only), citation look-ups, and publication figures on
  Repository indicators.

#### 10.3 Moving a storage unit's contents in an emergency

**Built.** When a freezer or tank fails, or has to be emptied for a defrost or a repair, staff
can move its contents together and bring them back from the same transfer record.

- **Transfer.** From a storage unit record, an operating role starts a transfer: the unit's
  top-level racks and shelves are listed, all selected, up to 200; staff choose the destination
  unit, the time and one reason. The form proposes a top-level slot number in the destination
  for each, keeping the rack's own number where it is not in use, and staff can change any of
  them. Saving records one move event per rack or shelf, with its boxes and specimens, as a
  single move does today, and groups them under a numbered transfer.
- **Destination.** The choices are active units, shown with their storage class, nominal
  temperature and occupied slots. A unit of another storage class can be chosen: the class is
  shown, never used to refuse, as elsewhere. The product does not know how many racks a unit
  physically holds; that stays the staff's check.
- **Return.** From the transfer, staff return the contents: the form proposes each rack's
  original slot and names any slot taken since, for which staff choose another. Returning part of
  a transfer is allowed. The transfer shows where each rack went and whether it came back.
- **Register.** Transfers filter by unit, date and whether everything was returned, and export
  their columns. A unit record lists the transfers out of it and into it.
- **Basis.** ISBER Best Practices, 5th ed., H9, pp. 123–124 (best practice: a written procedure
  for transferring specimens from a failed unit and for their return, documenting the unit and
  the locations they were moved to), I3.1, p. 133 (mass movement of specimens and efficient
  documentation of moving large numbers, for example when a freezer fails) and J8, p. 164 (a
  standard storage configuration helps transfer on a unit failure); NCI Best Practices, 4th ed.,
  C.2.8.5, p. 53 (tested procedures for freezer failures that include transfer and chain of
  custody).
- **Done means.** On the demonstration, a technician moves every rack of a freezer with an open
  excursion to a second freezer with one save, the specimens' locations and each rack's Moves
  show it, and the technician later returns them from the transfer. Tests show that two transfers
  claiming the same slot cannot both succeed, that one rack that cannot move saves nothing and is
  named, that a return proposes the original slots and names a taken one, and that holds do not
  block the move, as for any protective relocation.
- **Leaves out** naming backup units or judging whether backup capacity is enough, linking a
  transfer to an excursion (the reason can quote its number), ranking specimens by how critical
  they are, moving single boxes or specimens between units (the existing moves and 8.1), and a
  capacity for a unit's top level.

#### 10.4 Emergency transfer CSV

- **Who and why.** Staff reviewing an emergency move can see each rack and shelf on the
  transfer record. The Storage transfers register CSV gives counts per transfer. A CSV of
  the detail rows lets staff reconcile each recorded slot with their emergency response
  records without retyping the table.
- **Download.** From a saved transfer, export one row per rack or shelf in original slot
  order. Include the transfer number, recorded rack or shelf code, original and destination
  unit codes and slots, and the time of the outward move. Show whether a return was recorded
  against the transfer. For a recorded return, include its actual unit, slot and time.
  Read these values from the recorded moves, so a later location change leaves them intact.
  Use the transfer detail's existing read permissions and the storage export's CSV escaping
  and audit rules. Include only transfer and container fields.
- **Done means.** Transfer two synthetic racks from FREEZER-A to FREEZER-B: Z-RACK from
  slot 1 to slot 5 and A-RACK from slot 2 to slot 4. Return Z-RACK to FREEZER-A slot 3
  after another rack takes slot 1. Move A-RACK separately. A viewer downloads two rows
  in that order. Z-RACK shows FREEZER-A slot 1, FREEZER-B slot 5 and FREEZER-A slot 3
  with the recorded return time. A-RACK shows FREEZER-A slot 2 and FREEZER-B slot 4
  with no recorded return. Move Z-RACK again and verify that the exported rows are
  identical. The download records the viewer, transfer number and row count in export
  history. A direct request from an account without a staff role is refused.

### Milestone 11: processing and existing inventories

Batch splits let staff apply one recipe to a tray of specimens. Bringing in existing stock
also needs a way to record its lineage. A repository that moves its existing inventory into the product,
or takes in a collection from another custodian, brings specimens that are already divided; the
specimen import records links between those rows. The order follows daily use: processing happens
with every delivery, migration once per inventory. Item 11.1 changes the split and the Specimens
register. Item 11.2 builds on the import columns added in 9.1 and 9.2.

Rules for every item in this milestone:

- **Roles.** The existing roles and permissions, unchanged. Splitting and importing stay with
  administrators, managers and technicians, as today.
- **The single action's rules apply to each record.** As in milestone 8: each parent in 11.1
  passes the checks a single split applies, rechecked under the lock, and each row in 11.2 the
  checks of the existing import. A step commits whole or not at all and names what stopped it.
  11.1 creates at most 200 specimens per step; 11.2 keeps the import's limits.
- **Lineage stays fixed.** A child gets its own specimen ID and one parent, fixed once saved, as
  a split's child is today. Nothing in this milestone changes an ID, merges specimens or moves a
  child to another parent.
- **Never overwrite.** Corrections add a record with a reason. No record is deleted.
- **Privacy.** No donor information. Import files carry coded identifiers only, with the usual
  warning against identifying text; the demonstration uses synthetic files.
- **Presentation and help.** `docs/ui-standards.md`, page help for every changed page, and a
  changelog entry per item.
- **Leaves out** for the whole milestone: pooling several parents into one child, worklists for
  liquid-handling robots or plate readers, and reading another system's database directly.

#### 11.1 Splitting several specimens in one step

- **Who and why.** Technicians processing a delivery: each tube of plasma, serum or urine is
  divided into aliquots, or each blood tube gives a DNA extract, before anything is stored.
  On the single-parent form, staff set the type, container, amount and position for each of
  1 to 50 children. Use it when the children need different settings. The batch avoids filling
  twenty forms and eighty rows to make four equal aliquots from each of twenty tubes.
- **Select.** From the Specimens register, select up to 50 parents. Rows the single split would
  refuse (stored and not checked out, nothing on hand, a use or all-use hold, outside the
  repository) are disabled with the reason, as in 8.1.
- **One recipe.** Staff choose once for every selected parent: aliquots or derivatives; the
  number of children per parent (1 to 50); the child container; the amount of each child; and the
  optional Procedure. For derivatives they also choose the child type and unit, the amount taken
  from each parent, and the processing method 9.2 asks of a derivative split. For aliquots the
  amount taken is the children's total, in the parent's unit. The form lists each parent with
  its amount on hand and the amount to be taken, and names a parent that has too little; staff
  deselect it or record it on its own. The children of one step number at most 200.
- **Store.** Optionally, staff choose a box. The form proposes its free, unblocked positions in
  fill order for every child, parent by parent, and staff can change any of them, as 8.1 Store
  does. If the box has too few free positions the form says how many fit. Children left without
  a position wait in the bench dashboard's "Registered, not stored" queue.
- **Save.** One save records, for every parent, what a single split records: the derivation,
  the debit on the parent's ledger and each child with its own ID, registration and custody
  entry. Children take from their parent what a split child takes today, and the details 9.2
  says a child takes. Afterwards the page lists the new children in order with Print labels,
  using the existing label PDF and its limit of 200.
- **Basis.** NCI Best Practices, 4th ed., C.2.4.1.2, p. 49 (among the handling and processing
  factors, the number of aliquots prepared from each specimen is a critical one; several small
  aliquots limit freeze-thaw cycles of stored samples) and C.6.2.1, p. 65 (each aliquot or
  extract is a new sample with its own identifier and a recorded origin); ISBER Best Practices,
  5th ed., J3.1.3, p. 149 (the relationship from the source specimen to each aliquot or derivative
  should be tracked) and J7.3.1, p. 163 (when stored specimens are thawed, large-volume liquid
  specimens such as sera, plasma and urine may need to be processed into smaller aliquots for
  distribution to several end-users). No source asks for several parents to be split in one step;
  doing so is a product choice, as 8.1's batches are.
- **Done means.** On the demonstration, a technician selects the specimens in the bench
  dashboard's "Registered, not stored" queue, splits each into aliquots of the same volume,
  stores the children in one box in fill order with one save and prints their labels. Tests show
  that one parent with too little on hand, or one that gained a use hold after the form opened,
  saves nothing and is named; that two steps claiming the same position cannot both succeed; that
  every parent's ledger and history and every child's history show their own entries; that a
  derivative split records the processing method; and that a step of more than 200 children is
  refused.
- **Leaves out** a different recipe for each parent and another identifier for each child (the
  single split stays for both), splitting from a file, recording process loss in the same step (a
  consumption entry, as today), choosing the box automatically, and splitting a stored specimen
  without checking it out first.

#### 11.2 An existing inventory with its lineage from a file

- **Who and why.** A repository that starts using the product with specimens already in its
  freezers, or that takes in a collection from another custodian. Such an inventory is already
  divided into parents, aliquots and extracts. Parent links keep each specimen traceable to its
  family. Milestone 9.1 keeps the earlier system's number as an identifier. Staff compare
  grouped totals with the earlier inventory and follow each registered row to its specimen.
- **Columns.** Two new optional columns in the specimen import: `parent_row_key`, the row key of
  the parent in the same file, and `derivation`, aliquot or derivative, required when a parent is
  named. Files without them import as today.
- **Child rows.** A parent row can come before or after its children, and a child can be the
  parent of further rows. A row cannot be its own ancestor. A child row leaves blank what a split
  child takes from its parent (participant, collection, collection time, processing start and
  end times, and prior thaws) and takes those values from the parent row; a value in one of those
  columns is an error that names the column. An aliquot has its parent's type and unit; a
  derivative names its own. The details of 9.2 follow the rules 9.2 sets for children.
- **Amounts.** Each row's quantity is what the container holds today, as recorded in the earlier
  system. A child row takes nothing from its parent's ledger: the parent's derivation is recorded
  as imported, with no amount taken, and its history names the import. The derivation links to
  the validated import. A database constraint requires zero consumption for imported derivations
  and positive consumption for splits performed in the repository.
- **Validation and commit.** As today, validation saves the batch without registering specimens.
  It counts all errors and retains the first 200, with the row and column for field errors.
  An error in a parent row would also block its children and name them. Committing registers
  every row or none.
- **Totals to compare.** The validation result and the committed import show totals that staff
  compare with the earlier system before they commit: rows by specimen type and by lineage
  (primary, aliquot, derivative), the total amount per type and unit as exact decimals, rows per
  collection and per box, and the number of families (primaries with at least one child in the
  file). They download as CSV for staff to compare with the source.
- **Basis.** ISBER Best Practices, 5th ed., I3.1, p. 133 (the inventory system should facilitate
  bulk upload, for example from a spreadsheet), I3.7.1, pp. 137–138 (in legacy data migration the
  identifiers and associated data should be integrated fully; re-entering data by hand introduces
  errors), I3.7.2, p. 138 (reconciliation during a migration compares the transferred data with
  the source, for example with simple descriptive statistics, looking for missing, duplicated or
  incorrect records), J3.1.3 and J3.1.3.1, p. 149 (lineage from parent to aliquot or derivative is
  tracked, a specimen stays traceable to all its previous stages, and legacy specimens keep
  traceability to their historic references); NCI Best Practices, 4th ed., B.12.3, p. 34 (before
  accepting a legacy collection, a data migration plan covering data quality and the mapping of
  data elements) and C.6.2.1, p. 65 (the origin of each sample is recorded).
- **Done means.** On the demonstration, a technician validates a synthetic file of a collection
  from an earlier system: primary specimens with their earlier numbers in a 9.1 identifier
  column, aliquots and an extract naming their parent rows. The technician compares the totals,
  commits, and opens an aliquot whose record shows its parent and whose parent lists its
  children. Tests cover a child before its parent in the file, a parent row key that does not
  exist, a cycle, an aliquot of another type or unit, a child row with a participant or
  collection time filled in, a parent row in error blocking its children, no amount taken from a
  parent, totals that match the rows, all or nothing on commit, and an earlier file without the
  new columns importing as before.
- **Leaves out** a parent that is already in the product (split it on its record or with 11.1),
  registration, storage and custody dates from the earlier system (recorded as of the commit; the
  earlier number kept under 9.1 leads back to them), specimens the repository no longer holds,
  holds, consent records and requests from the same file, converting another system's export,
  and comparing with the source inside the product.

#### 11.3 Comparing individual import rows

- **Who and why.** Before registering an existing inventory, staff can inspect each row
  online and download grouped totals. The totals can agree even when two aliquots have
  each other's parent identifiers or storage positions. A row-level CSV lets staff compare
  the values the importer will use with a separate export from the source inventory.
- **Download.** On a valid, uncommitted specimen import, staff who can view that import can
  download one record per validated row in source order. Include the source line and row key,
  parent row key and lineage, specimen and container type codes, exact quantity and unit,
  collection code, and box code and position label. Leave unavailable values blank. Follow the
  existing import access, CSV safety and export audit rules. Comparing the two files happens
  outside the application.
- **Basis.** [ISBER Best Practices, 5th ed. (2023), § I3.7.2, p. 138](https://cdn.ymaws.com/www.isber.org/resource/resmgr/best_practices/isberbestpracticeseng-5thedi.pdf#page=138)
  recommends comparing migrated data with its source and includes broken relationships and
  incorrect values among the issues to check. This is voluntary international guidance. A CSV
  for comparison before registration is a product choice.
- **Done means.** Validate a synthetic source inventory with two parents of the same type,
  unit and collection and one aliquot from each. Use stable source references as row keys.
  Validate a second file with the aliquots' parent keys swapped. Both files pass validation
  and have the same grouped totals. Their row CSVs identify the different parent for each
  aliquot by row key and source line, preserve exact quantities, and show the box and position
  from the preview. Downloading either file creates no specimens and leaves the batch
  uncommitted. Another technician can download the same rows. Direct downloads are refused
  to viewers and accounts without a staff role.

#### 11.4 Registration receipt for specimen imports

- **Who and why.** After a migration, staff need the new specimen IDs to reconcile their
  source inventory. The import's **Registered specimens** table joins each source line and
  row key to its assigned specimen ID. The row CSV in 11.3 is available before commit, when
  IDs have yet to be assigned. The registration receipt gives staff the mapping for
  reconciliation outside the application.
- **Receipt.** From a committed specimen import, staff who can view that import can download
  one CSV record per registered specimen, in source order, with the source line, row key and
  assigned specimen ID. Use the CSV record number for older imports that retained record
  numbers. The mapping comes from the saved import and its commit, so later custody or
  quantity changes leave it unchanged. Apply the existing import permissions, CSV safety
  and export audit rules. The receipt contains only those three fields.
- **Done means.** Validate a synthetic two-row inventory with the aliquot listed before its
  parent and assigned to a free position. Give each row a distinct source key. A direct
  receipt request before commit is refused. After commit, another technician downloads two
  records in file order. Each line and key maps to the accession linked from
  **Registered specimens**, even though the parent was registered first. Check out the
  aliquot and verify that a second download gives the same mapping. The download records
  the actor, import and row count in export history.
  For a committed import that retained CSV record numbers, verify that the receipt labels
  them as record numbers. Direct downloads are refused to viewers and accounts without
  a staff role.

#### 11.5 Downloading specimen import validation errors

- **Who and why.** Staff correcting an inventory CSV can use a spreadsheet to match
  validation problems to the source file by line and column. The import detail retains
  only the first 200 problems, as covered by
  [the import limits test](../specimens/tests/test_import_limits.py).
- **Download.** Where the specimen import detail shows saved validation errors, staff
  who can view the import can download one CSV record per retained problem in the order saved.
  Include the source line (CSV record number for older imports), row key, column and
  problem as shown on the page. Leave unavailable fields blank for file-level problems.
  The existing notice gives the retained and total counts when the list was truncated.
  Use the existing import permissions, CSV safety and export audit rules. A download uses
  the saved validation, creates no specimens and claims no positions.
- **Done means.** Validate a synthetic file with 201 well-formed rows, each with a
  distinct row key and an unknown specimen type code as its only error. Download the
  error CSV as another technician. It contains 200 records in source order. Each has
  the expected source line, row key, specimen type column and saved message. The page
  still shows 200 of 201 errors.
  With a separate file missing a required header, verify that the file-level problem
  appears with blank row fields. Verify that a valid import offers no error CSV, viewers
  and accounts without a staff role are refused on a direct request, and each successful
  download records the actor, import and exported count.

### Milestone 12: two-dimensional labels and rack scans

Tubes for ultra-low and liquid nitrogen storage often come with a two-dimensional code on the
side or underneath, and a rack of them can be read in one pass by a reader that writes a file of
positions and codes. This milestone adds square Data Matrix labels, storage from a rack scan
and matching of tube codes during a box audit. It uses the tube identifier recorded in 9.1. The label comes first because an evaluator prints one in
the first hour; the rack scan builds on it and on 8.1; the audit change is the smallest.

Rules for every item in this milestone:

- **Roles.** The existing roles and permissions, unchanged. Any role prints labels, as in 9.3.
  Storing and checking in stay with `admin`, `manager` and `technician`, as in 8.1.
- **The specimen ID stays the identifier.** A label encodes the specimen ID or location code, as
  today. A code printed on the tube by its maker is a 9.1 identifier of a kind whose values are
  unique. A code read from a scan matches the specimen ID first and then the current identifiers
  of unique kinds, as the top bar does. A kind that allows repeated values never matches a scan.
- **One file format.** Scan files use the normalized scanner CSV the box audit already reads
  (working defaults above). Formats written by particular instruments wait under Exploring until a
  repository supplies sample files. The software drives no printer, reader or other device.
- **The single action's rules apply to each specimen.** As in 8.1: each specimen passes the
  checks it would pass on its own record, rechecked under the lock; a save commits whole or not
  at all and names what stopped it.
- **Privacy.** A scan file holds positions and codes only. The demonstration uses synthetic
  codes.
- **Presentation and help.** `docs/ui-standards.md`, page help for every changed page, and a
  changelog entry per item.
- **Leaves out** for the whole milestone: RFID, a label designer, printer command languages,
  extra fields on the label, automated stores and reading a scanner directly.

#### 12.1 Data Matrix labels

- **Who and why.** Technicians labelling cryovials and anyone reading them with a
  two-dimensional imager. A square symbol fits the small flat area of a 0.5 or 2 mL tube where a
  Code 128 barcode of the same ID would be too long, and it can be read at any angle.
- **Print.** The specimen label preview and the 9.3 location label preview offer a choice of
  symbol: Code 128, as today, or Data Matrix (ECC 200). The deployment setting
  `LABEL_SYMBOLOGY` (`code128` or `datamatrix`, default `code128`) chooses the preselected
  option, so existing deployments print as before. A Data Matrix label carries the symbol, which
  encodes exactly the specimen ID or location code, and the same text in human-readable form
  beside or under it. Nothing else is added. The existing checks apply: 1 to 32 printable
  characters, a symbol and text that fit the configured stock, up to 200 labels per PDF and one
  label per page. A code that does not fit is named with the size it needs and nothing prints.
- **Record.** Each print is audited as today, and the entry also records the symbol used.
- **Encoder (decided 2026-12-18).** Python Barcode draws only linear symbols, and no package in
  the lock file encodes Data Matrix. The item writes the encoder in the product as one small
  module in `specimens/` that uses no new runtime package. It encodes in ASCII mode, with digit
  pairs packed into one codeword, and adds Reed-Solomon error correction over GF(256) with the
  field polynomial 0x12D. It places modules with the standard ECC 200 placement and supports only
  the square, single-region sizes from 10 × 10 to 26 × 26. A 32-character code of any printable
  characters fits in 24 × 24, so the product needs no larger size and no rectangular size. The
  encoder returns a module matrix. The label template draws it as SVG rectangles inside the
  label, with a quiet zone of two light modules on every side (the standard asks for at least
  one), and WeasyPrint writes them to the PDF as vector shapes, as it does the Code 128 bars. The
  module size is a product default, and the existing fit check measures the symbol, quiet zone
  and text against the stock. Nothing changes in the container image.
  The implementation uses sizes from 10 × 10 through 24 × 24, which cover the printable label
  codes, and a module size of 0.35 mm.
- **Decoder for tests.** `zxing-cpp` (Apache-2.0; its wheels contain compiled code and need no
  system library) is added to the `dev` dependency group only and listed in
  `THIRD_PARTY_NOTICES.md` as an optional test tool. `uv sync --no-dev` in the image leaves it
  out. A prototype of this encoder, outside the repository, round-tripped 2,124 codes through
  that decoder with no failure (see the evidence below).
- **Basis.** ISBER Best Practices, 5th ed., J3.1.1, p. 147 (a specimen ID can be a code such as a
  barcode, including two-dimensional codes on the container, and should have a human-readable
  part), J3.1.2.1, p. 148 (one- or two-dimensional barcodes; two-dimensional readers generally read
  both; pre-coded containers favoured at ultra-low temperatures) and J3.1.5, pp. 149–150
  (containers coded two-dimensionally on the side or bottom are recommended where storage may be
  automated). Data Matrix ECC 200 is specified in ISO/IEC 16022, which was not read. The
  encoder's correctness rests on the round-trip tests below and on agreement with independent
  encoders.
- **Depends on** the specimen labels of milestone 3 and the location labels of 9.3.
- **Done means.** On the demonstration, a technician selects five specimens on the Specimens
  register, chooses Data Matrix, previews and downloads a PDF with five pages, each carrying one
  square symbol and the specimen ID as text; a box label prints the same way. Tests show that:
  - the encoder's matrix for a few fixed synthetic codes equals stored reference matrices;
  - every code in a fixed set reads back exactly through `zxing-cpp`, and so does a seeded random
    set of at least 2,000 codes. The fixed set covers 1 and 32 characters, digits only, mixed
    case, a space, every printable punctuation mark, `VP-` specimen IDs and location codes. Each
    code is rendered from the module matrix with its quiet zone, and the tests check that the
    symbol is square, at most 24 × 24 and surrounded by its quiet zone;
  - Code 128 stays the default;
  - the audit entry records the symbol;
  - a code that does not fit is refused with nothing printed;
  - the limit of 200 holds.

  One browser journey, which already has Poppler, rasterizes a page of the downloaded label PDF
  and decodes it with `zxing-cpp` to the specimen ID.
- **Size.** Medium: one setting, one choice on two previews, a label template branch, an encoder
  of about 160 lines and a test-only dependency.
- **Leaves out** QR codes, rectangular Data Matrix sizes, encodation modes other than ASCII, a
  second line of data on the label, reading the printed label with a physical scanner (the
  repository qualifies its scanners, as for Code 128) and printing on the tube itself.

#### 12.2 Storing a scanned rack

- **Who and why.** A technician who has filled a rack or box of pre-coded tubes reads it in a rack
  reader and wants the inventory to match the file, without selecting 96 specimens and typing 96
  positions. 8.1 stores and checks in several specimens chosen on the register.
- **Upload.** On an active box record, an operating role chooses Store from a scan file and
  uploads the normalized scanner CSV for that box: `box,position,state,accession`, one row per
  position of the box's grid, at most 128 KiB, as in box audits. The `accession` column holds the
  code read, which may be a specimen ID or a tube's identifier.
- **Preview.** Nothing is saved yet. Each row is shown with its position, the code read, the
  specimen it matched and one outcome: already recorded at this position (no change); to store
  (registered and not yet stored); to check in (checked out); recorded elsewhere (named with its
  current path and not moved; staff use Relocate); unknown code; not eligible, with the reason the
  single action would give; position blocked or recorded as holding another specimen; or empty
  where the records show a specimen. Check-in rows ask for the thaw answer per specimen, as the
  8.1 check-in does, with one choice that can be applied to all.
- **Save.** One save stores and checks in every row marked to store or to check in, at its
  position, through the 8.1 services. Each specimen gets its own custody entry whose reason names
  the scan file and row. At most 200 specimens change per save, the 8.1 limit; a file that would
  change more is refused and names the count. The other outcomes change nothing; the page lists
  them and offers to open a box audit for the box. The file is not kept; the audit trail records
  its name, a SHA-256 digest and the row count with the save.
- **Rules.** Validation errors name the row, as the box audit's do. If a position is claimed or a
  specimen changes between preview and save, the save fails, names it and saves nothing.
- **Basis.** ISBER Best Practices, 5th ed., I3.1, p. 133 (the system should facilitate bulk upload,
  for example from a spreadsheet or a plate read of bottom-barcoded vials, and automatically
  assign space for incoming specimens) and J3.1.2.1, p. 148 (pre-coded containers); NCI Best
  Practices, 4th ed., C.6.2.3, p. 66 (cross-referencing pre-existing physical identifiers such as
  barcodes). Reading a box in one upload and the outcomes above are product choices.
- **Depends on** 8.1 (store and check-in services and limits), 9.1 (identifiers of unique kinds)
  and the scanner CSV parser of box audits.
- **Done means.** On the demonstration, a technician uploads a synthetic scan file for an empty
  box naming eight registered, unstored specimens by their container barcodes, one unknown code
  and one specimen stored in another box. The preview lists eight to store, the unknown code and
  the specimen recorded elsewhere. After saving, the box grid shows the eight and each history
  names the file and row. Tests cover two saves claiming the same position, a specimen that gains
  a use hold after the preview, a code that matches only a kind allowing repeated values, the
  specimen ID taking precedence, a malformed file named by row, more than 200 changes refused,
  nothing saved on any failure and a viewer refused.
- **Size.** Medium: one upload page with a preview, reusing the audit parser and the 8.1
  services.
- **Leaves out** registering new specimens from a scan (the specimen import records type, amount
  and collection), moving specimens recorded elsewhere, reading a whole rack of several boxes in
  one file and instrument-specific formats.

#### 12.3 Tube codes in box audits

- **Who and why.** Staff read racks by the tubes' own codes. Before 12.3, a box audit treated
  those codes as discrepancies because it only compared specimen IDs.
- **Change.** In manual entry and in the scanner CSV, an observed value matches the specimen
  expected at that position when it equals the specimen ID or a current identifier of a unique
  kind. The audit shows the value read and the specimen ID it matched. A value that matches a
  different specimen is a discrepancy naming that specimen. Codes that differ only in letter
  case must identify different specimens. Completion uses the frozen expected inventory and
  records evidence without changing inventory. Completed audits keep the results they were
  completed with.
- **Basis.** ISBER Best Practices, 5th ed., I3.1, p. 133 (the system should enable locating
  specimens during audits) and J3.1.3.1, p. 149 (traceability to identifiers from other
  organizations); NCI Best Practices, 4th ed., C.6.2.3, p. 66.
- **Depends on** 9.1 and box audits (milestone 5); useful without 12.2 for tubes registered with a
  container barcode.
- **Done means.** On the demonstration, a manager audits a box of DNA extracts by uploading a scan
  file of their container barcodes and the audit completes with no discrepancy. With two codes
  swapped, the audit shows two discrepancies naming both specimens. Tests cover the specimen ID
  taking precedence, an ended identifier not matching, a kind allowing repeated values not
  matching and an earlier completed audit unchanged.
- **Size.** Small: the matching step of the audit and its display.
- **Leaves out** location checks and pull confirmation, which record what staff found rather than
  a code.

### Milestone 13: fields the repository defines

The product records a fixed set of descriptors, and 9.2 lets a repository define catalogue
entries for collection method, additive and processing method. A study often needs one more
descriptor of the specimen or its handling: the fill level of a tube, minutes on ice before
processing, the lot of a stabilising reagent, the bench that processed it. A repository can now
define these fields and record values one specimen at a time (13.1) or import values, filter
the register and export matching specimens (13.2).

Rules for every item in this milestone:

- **Roles.** `admin` and `manager` define fields, as they manage catalogues. `admin`, `manager`
  and `technician` record a value where none is set. Changing a recorded value is a correction by
  `admin` or `manager` with a reason, through Correct specimen. `viewer` reads.
- **A field describes the specimen, not the donor.** Fields hold facts about the specimen or its
  handling. The definition form and every text value carry the usual warning against identifying
  or clinical text; the product cannot check what a text contains. There is no date type: a date
  about a person is an identifier, and the specimen's own times already have fields.
- **Catalogue rules.** A field has a code, a name, help text, a type, the specimen types it
  applies to (all when none is chosen), whether an aliquot takes its parent's value, and an active
  flag. Types: text (up to 200 characters, trimmed), number (exact decimal with 0 to 6 decimal
  places and a unit written as text), yes or no, and a choice from options, each with its own code
  and name. A field or option that a specimen uses keeps its code and cannot be deleted; it is
  retired instead and still shows on the specimens that have it. Definitions have change history
  and CSV export, as other catalogues do.
- **Never overwrite.** A correction adds a version with a reason and keeps the earlier value.
- **No effect on gates.** Field values do not change eligibility, consent checks, holds or stock,
  and do not appear on labels, pick lists or manifests.
- **Presentation and help.** `docs/ui-standards.md`, page help for every changed page, and a
  changelog entry per item.
- **Leaves out** for the whole milestone: custom forms and workflows, fields on participants,
  shipments, equipment or other records, required fields, computed fields, and clinical or donor
  data.

#### 13.1 Defining fields and recording values

- **Who and why.** A manager setting up a new study adds the descriptors its protocol asks for;
  technicians record them at registration and on the record.
- **Define.** A Specimen fields catalogue with the attributes above, listed and exported like the
  9.2 catalogues.
- **Record.** Register specimen shows the active fields that apply to the chosen specimen type.
  The specimen record shows them in a panel of their own, each with its value or "Not recorded".
  An operating role sets a missing value from the record. A split gives each aliquot its parent's
  value for fields marked to pass to aliquots; derivatives take none. Validation runs on the
  server: the type, the number of decimal places, an active option, a field that applies to the
  specimen's type.
- **Audit.** Definition changes appear in catalogue history; values and corrections appear in the
  specimen's history with who, when, the old and new value and the reason.
- **Basis.** ISBER Best Practices, 5th ed., I3.2, pp. 133–134 (the repository identifies and
  defines the descriptors relevant to its processes; study-specific data stored with specimens
  supports selection and reporting; predetermined pick-lists are preferred to free text); NCI Best
  Practices, 4th ed., C.6.3.2, p. 67 (systems may use their own data elements internally and
  should allow translation to established standards).
- **Depends on** the specimen catalogues of milestone 2 and the correction flow of 9.2.
- **Done means.** The demonstration seeds two fields for plasma: a tube fill level (choice of
  full, partial, low) and minutes on ice (number, 0 decimal places, unit "min"). A technician
  registers plasma with a fill level, a manager corrects it with a reason and the history shows
  both values. Tests cover each type's validation, exact decimals, a retired option refused for a
  new value but still shown, a field that does not apply to the type refused, aliquots taking the
  value only when the field says so, derivatives taking none, a viewer refused and a retired field
  keeping its values.
- **Size.** Medium: one catalogue model with options, a value model with versions, and changes to
  registration, the record, the split and Correct specimen.
- **Leaves out** the import, register and export (13.2).

#### 13.2 Fields in imports, the register and exports

- **Who and why.** Staff importing a cohort's specimens and anyone choosing specimens by a field.
- **Import.** Optional columns `field_CODE` with the active field's exact code, as `identifier_CODE`
  works. Values are validated as on the form and errors name the row and column. A choice takes the
  option code. Lineage rows of 11.2 follow the aliquot rule of 13.1.
- **Register and export.** The Specimens register filters by a field: a choice or yes or no by
  value, a number by a range, text by containing. Each field is an optional column. The CSV export
  appends one `field_CODE` column per field, ordered by code, with numbers as exact decimals.
  The register's count rule applies: a filter's count equals the rows the export writes.
- **Basis.** ISBER Best Practices, 5th ed., I3.1, p. 133 (bulk upload), I3.2, p. 134 (query
  capability for all data stored) and I3.10, p. 141 (reports in formats such as CSV).
- **Depends on** 13.1.
- **Done means.** On the demonstration, a technician imports a synthetic file with a fill-level
  column, filters the register to plasma with a low fill level and exports it. Tests cover an
  unknown field code named by column, an invalid value named by row and column, export columns
  and order, and the filter count equal to the exported rows.
- **Size.** Medium: import columns, one filter per type and export columns.
- **Leaves out** showing fields when allocating and sending them to a recipient, which waits for
  the decision on specimen data for recipients.

### Milestone 14: connecting other systems and people

A repository that holds real records connects the inventory to other systems, signs staff in with
their institutional account and expects to be told when work waits for them. Scripts can read individual specimens,
filtered lists and box grids.
Staff can sign in locally or through a configured institution, with an optional local second
factor, and see waiting work on dashboards. The order goes from the smallest safe step to the widest:
a token and one read-only look-up, then lists, then institutional sign-in, then email.

Rules for every item in this milestone:

- **Roles.** The existing roles and permissions, unchanged. An interface call acts as the person
  who issued the token, and that person's current roles are checked on every call: removing a role
  or deactivating the account stops access at once.
- **Read only.** Nothing in this milestone lets another system create, change or delete a record.
- **Same scope and the same privacy.** Each interface response is built from the queryset of the
  page it mirrors, with the same server-side checks. In this milestone no response or email
  carries a participant code, a collection or processing time, or free text staff wrote.
- **Audit.** Issuing and revoking a token, linking and unlinking a sign-in provider and each email
  summary sent are audited. Each interface call is logged with the person, token, resource, time
  and number of records returned.
- **Conventional.** Plain Django views returning JSON under `/api/v1/`, using django-allauth for
  sign-in as today; a new framework dependency needs maintainer approval first. Within `v1`
  changes stay backward compatible.
- **Presentation and help.** `docs/ui-standards.md`, page help for every changed page, a changelog
  entry per item, and the interface described in `docs/workflows.md` with synthetic examples.
- **Leaves out** for the whole milestone: writing through the interface, accounts that are not a
  person, webhooks, SAML and LDAP, creating accounts or roles from another system, and alarms,
  which belong to monitoring under Later.

#### 14.1 Access tokens and a specimen look-up

- **Who and why.** A data manager whose script, or an institutional system, needs to know what a
  specimen is and where it is stored, without copying screens or downloading a register.
- **Tokens.** On their account page, any staff member creates a personal token with a name and an
  expiry of up to 365 days (90 by default). Creating one requires the person to confirm their
  password or second factor again. The value is shown once and stored only as a hash. The person
  sees their tokens with creation, expiry and last use, and revokes any of them. An administrator
  lists every token and revokes any with a reason. A person holds at most five active tokens.
- **Look-up.** `GET /api/v1/specimens/<specimen ID>/` with the token as a bearer credential
  returns the specimen ID, type and container codes, status, quantity and unit as exact decimal
  strings, the parent's specimen ID, the current storage path and position or none, the scopes of
  active holds and current other identifiers. A missing, expired or revoked token gets 401; an
  account without a staff role gets 403; a specimen the person cannot read gets 404. Only `GET`
  is allowed. Sessions and cookies are not used.
- **Basis.** ISBER Best Practices, 5th ed., I3.7.1, pp. 137–138 (functionality to integrate with
  other systems, for example a public documented API; the system enforces integrity, security and
  audit trail requirements for external access); NCI Best Practices, 4th ed., C.6.3.4–C.6.3.5,
  p. 68 (a published, documented, backward-compatible API with a security layer at least as strong
  as other interfaces) and C.6.1.5, p. 65 (access logs with the user, time and type of access).
- **Depends on** the platform's accounts and audit trail; nothing else.
- **Done means.** On the demonstration, a technician creates a token, reads a seeded specimen with
  a command-line HTTP client, revokes the token and gets 401 on the next call. Tests cover the
  hash-only storage, expiry, revocation, a removed role, a deactivated account, a viewer allowed to
  read, a disposed specimen, no participant code in the response, `POST` refused and every call
  logged.
- **Size.** Medium: a token model and account page, one authentication check and one view.
- **Leaves out** lists (14.2) and the connection of an AI assistant, which is a separate proposal.

#### 14.2 Specimen and box lists through the interface

- **Who and why.** Systems that need sets of records: a study database checking which of its
  participants' specimens are available, or a dashboard reading capacity.
- **Lists.** `GET /api/v1/specimens/` accepts the Specimens register's filters and sort, validated
  by the same form, and returns pages of at most 100 records with a link to the next page. A filter
  error returns 400 and names the field. `GET /api/v1/boxes/<code>/` returns the box's path,
  grid and, for each position, whether it is free, blocked or holds a specimen ID.
- **Description.** `GET /api/v1/openapi.json` returns an OpenAPI 3.1 description of every
  interface route. A test fails when a route is missing from it.
- **Basis.** As 14.1; NCI C.6.3.4, p. 68 also asks for automated conformance testing.
- **Depends on** 14.1.
- **Done means.** On the demonstration, a token lists available plasma in one freezer page by page
  and reads a box. Tests cover a filter's count equal to the register's, pagination without gaps or
  repeats while a specimen is added, a filter error, a box code shared with another kind of
  location, the description listing every route and each call logged with its record count.
- **Size.** Medium.
- **Leaves out** other registers, each a small later item, and exports of more than the register's
  limit.

#### 14.3 Sign-in through an institution's identity provider

**Built on the development branch.** See [Institutional sign-in](operations.md#institutional-sign-in)
for setup and the limits of testing with a simulated provider.

- **Who and why.** Institutions that require staff to sign in with their institutional account
  and its password and second-factor rules. Because local password sign-in remains, an
  administrator still deactivates the account here when someone leaves.
- **Configure.** The deployment names one or more OpenID Connect providers through environment
  settings (name, issuer URL, client ID and secret), using django-allauth's OpenID Connect
  provider. With none configured, the sign-in page is unchanged.
- **Sign in.** The sign-in page offers each provider. The first sign-in links the provider account
  to an existing, active staff account whose email address matches the provider's verified email
  claim; otherwise it is refused and nothing is created. Roles and approval permissions stay
  assigned in the application. A person who set up a second factor here is still asked for it.
  An administrator can unlink a provider from an account. Local password sign-in remains.
- **Platform.** The two products share the platform sign-in page, so this change is ported to
  OpenBGA Environmental LIMS. The pull request that builds 14.3 lists the platform files it
  changed so they can be carried over unchanged, and `docs/architecture.md` records the port or
  any difference that has to remain and why. The item works in this repository only; it
  prepares the port and records it, and opens no pull request elsewhere.
- **Basis.** ISBER Best Practices, 5th ed., I2.3.1, p. 131 (access rescinded when someone leaves;
  protection against shared credentials; multi-factor authentication);
  [NIST SP 800-63C-4, Digital Identity Guidelines: Federation and Assertions (July 2025)](https://csrc.nist.gov/pubs/sp/800/63/c/4/final);
  [OpenID Connect Core 1.0](https://openid.net/specs/openid-connect-core-1_0.html).
- **Depends on** the platform sign-in.
- **Done means.** The public demonstration has no provider, and its sign-in page is unchanged.
  Tests with a stubbed provider cover linking by verified email, refusal for an unverified email,
  no matching account or an inactive one, roles unchanged after sign-in, the second factor still
  asked, unlinking and the audit entries. A trial with a real institutional provider waits under
  Exploring.
- **Size.** Medium: settings, the sign-in template, an account adapter rule and tests.
- **Leaves out** turning off local passwords, single logout, SAML and LDAP.

#### 14.4 A daily email of waiting work

- **Who and why.** Approvers and managers who do not open the dashboard every day. Disposal
  approvals, request decisions and excursion and deviation reviews wait for a second person;
  service, training, agreement, consent and retention review dates come due.
- **Choose.** On their account page, a staff member turns on a daily summary (off by default).
  The option appears under Email addresses when daily mail is configured. Delivery requires a
  verified primary address.
- **Send.** A management command, run once a day by the deployment's scheduler, sends each person
  who chose it one email listing the counts and oldest ages from their home dashboard’s queues,
  with links. Counts come from the same querysets as the dashboard, so they match it. Nothing is
  sent when nothing waits, to inactive accounts, or twice on one day.
- **Rules.** No participant code, specimen detail or free text, only counts, ages and links.
  Only staff may opt in. Requesters and recipients receive no email.
- **Basis.** No source read asks for email summaries; this is a product choice that makes the
  second-person steps and repository-entered due dates above visible away from the dashboard.
- **Depends on** the dashboards of milestone 6 and the email settings the platform already has.
- **Done means.** The demonstration does not send email. Locally, with the console email backend,
  running the command after seeding prints a summary for the seeded manager whose counts match the
  manager dashboard. Tests cover matching counts, no email when nothing waits, no email to a
  person who did not choose it or is inactive, no participant code in the body and one email per
  day.
- **Size.** Medium.
- **Leaves out** an email for each event, temperature alarms, choosing queues one by one, text
  messages and email to anyone without a staff account.

### Milestone 15: saved searches and study visits

Staff can save a Specimens search for a weekly stock check and share it with colleagues.
Longitudinal studies collect at defined visits. Managers can define these visits (15.2).
The Visits report (15.3) shows which expected specimens have arrived.

Rules for every item in this milestone:

- **Roles.** The existing roles and permissions, unchanged. Visits are defined by `admin` and
  `manager`, as studies are.
- **Same scope.** A saved search or a visit report shows only what the person can already read,
  computed with the register's own queryset.
- **Privacy.** Visits are named and ordered, with an optional day offset from the first visit; no
  calendar date is stored for a visit. Participant codes appear only where the Specimens register
  already shows them.
- **Never overwrite.** Visit definitions and specimen visit corrections keep earlier values with a
  reason.
- **Presentation and help.** `docs/ui-standards.md`, page help for every changed page, and a
  changelog entry per item.
- **Leaves out** for the whole milestone: a general query builder across records, scheduling
  participants, visit windows and reminders, and collection kits (Exploring).

#### 15.1 Saved searches on the Specimens register

- **Who and why.** A manager who checks the same stock each week, for example available plasma
  from one collection in one freezer, and who wants colleagues to run the same search.
- **Save.** On the Specimens register, Save search stores the current filters and sort with a
  name, the owner and who can see it: only the owner, or all staff. A Saved searches menu lists the
  person's own and shared searches; opening one runs it now. The owner, or an administrator,
  renames, updates or removes it.
- **Rules.** The saved filters are validated again when opened; a filter that no longer applies,
  such as a retired catalogue entry, shows the register's usual error. Saving grants nothing: a
  shared search shows each person what they can read. Creating, changing, sharing and removing a
  search are audited.
- **Basis.** ISBER Best Practices, 5th ed., I3.10, p. 141 (the system should save report
  specifications for later use, allow them to be modified and shared with other users, and
  restrict access to reports to users with the required permissions).
- **Depends on** the Specimens register.
- **Done means.** On the demonstration, a manager saves and shares a search for available plasma
  in one freezer; a technician opens it, sees the same count and exports it. Tests cover the
  filters revalidated, a private search hidden from others, only the owner or an administrator
  changing it, and the audit entries.
- **Size.** Small: one model, a dialog and a menu on one register.
- **Leaves out** other registers (each a small later item), running a search on a schedule and
  emailing its results.

#### 15.2 Planned visits for a study

- **Who and why.** Managers running longitudinal studies with defined time points, and
  technicians who choose the visit from a list instead of typing it.
- **Define.** On a study, a manager defines visits: a code, a name, their order, an optional day
  offset from the first visit, and the expected specimens per visit as specimen type and count,
  for example two plasma and one buffy coat at baseline. A visit a specimen uses is retired, not
  deleted.
- **Record.** Register specimen and the specimen import (column `visit_code`) offer the visits of
  the study that governs the chosen collection. The specimen record shows the visit; its name fills
  the existing visit label. The visit is optional. Collections without active visits keep the
  free-text label. A later name change or retirement preserves earlier specimen labels. Children
  take the parent's visit, as they take the 9.2 details. A manager corrects the visit with a reason.
- **Basis.** NCI Best Practices, 4th ed., C.5.3.2, pp. 63–64 (a participant ID consistent across
  time points or collection events, time points clearly defined and their timing recorded
  consistently, and dates turned into times from a reference date where possible); ISBER Best
  Practices, 5th ed., I3.7.3, pp. 138–139 (visit number among the data that keep a specimen usable)
  and I3.2, p. 134 (pick-lists rather than free text).
- **Depends on** studies and collections (milestone 4) and the visit label of 9.2.
- **Done means.** The demonstration seeds a study with three visits. A technician registers plasma
  at Month 6 from the list and imports a file with `visit_code`; a manager retires a visit.
  Tests cover a visit from another study refused, an unknown code named by row and column,
  children taking the visit, the free-text label still working without visits, and history.
- **Size.** Medium.
- **Leaves out** the expected and received report (15.3) and calendar dates.

#### 15.3 Expected and received specimens by visit

- **Who and why.** Study managers checking which participants' visits are complete before
  answering a request or reporting to the study.
- **Report.** A Visits page on the study lists the participants with a consent record or a
  specimen in the study, one row each, and one column per visit. Each cell shows, per expected
  specimen type, the primary specimens registered against the expected count, and says complete,
  incomplete or none in words. Aliquots and derivatives are not counted. Staff filter by visit and
  completeness and export the table as CSV. Each count links to the Specimens register filtered to
  that participant, planned visit, specimen type and primary lineage, with the same count.
  The planned visit filter distinguishes visits that share a name and remains accurate after
  a rename. The visit label filter still matches the text recorded on each specimen.
- **Basis.** NCI Best Practices, 4th ed., C.5.3.2, pp. 63–64; ISBER Best Practices, 5th ed., I3.10,
  p. 141 (reporting from the inventory system).
- **Depends on** 15.2, and 9.4 for participants imported before their specimens arrive.
- **Done means.** On the demonstration, a participant missing a Month 6 buffy coat shows that visit
  as incomplete, the link opens the matching specimens and the export has the same cells. Tests
  cover aliquots not counted, a retired visit kept while specimens use it, counts equal to the
  linked rows and a query count that does not grow with the number of participants.
- **Size.** Medium.
- **Leaves out** targets and deadlines, enrolment, and reminders.

#### 15.4 Visits with missing specimens

- **Who and why.** Staff checking a study's receipts need one list of participants missing
  any expected specimens. With **All visits**, the same participant can appear in separate
  exports for **Incomplete** and **None**.
- **Filter.** On the Visits report (15.3), **Incomplete or none** under **Completeness** shows
  a participant once if any displayed visit is Incomplete or None. The individual filters,
  cell statuses and counts stay the same. The audited CSV uses the same selection and order.
  A missing registration says nothing about when a visit is due.
- **Done means.** Use a synthetic study expecting two primary plasma specimens per visit.
  Register the counts below. As a viewer, choose **Incomplete or none**.

  | Participant | Baseline | Month 6 |
  |---|---|---|
  | SYN-A | 1 | 0 |
  | SYN-B | 2 | 1 |
  | SYN-C | 2 | 2 |

  For Baseline the report and CSV show only SYN-A. For Month 6 both show SYN-A (None)
  and SYN-B (Incomplete). With **All visits** both show SYN-A and SYN-B once each, with
  both visit columns. Verify that the export records the filter and row count and that
  an account without a staff role cannot open the report or download the CSV.

#### 15.5 Participants with all visits complete

- **Who and why.** A study manager reporting on a series of visits needs a list of participants
  who met the plan at every visit. With **All visits** selected, **Complete** matches even one
  complete visit. In the [Visits report tests](../distribution/tests/test_visit_report.py),
  a participant with no plasma at Baseline and more than expected at Month 6 appears in
  both the **Complete** and **None** results.
- **Filter.** On the Visits report, **All displayed visits complete** under **Completeness**
  includes a participant once if every displayed visit meets or exceeds the current count for
  each expected specimen type. **Complete** matches at least one visit. With one visit
  selected, the two filters give the same results. A study with no reportable visits keeps
  its empty report and has no export.
- **Done means.** Use the synthetic study from 15.4. Add SYN-D with three primary plasma
  specimens at Baseline and none at Month 6. As a viewer, check the report and CSV in
  ascending participant order.

  | Visit selection | Complete | All displayed visits complete |
  |---|---|---|
  | All visits | SYN-B, SYN-C, SYN-D | SYN-C |
  | Baseline | SYN-B, SYN-C, SYN-D | SYN-B, SYN-C, SYN-D |
  | Month 6 | SYN-C | SYN-C |

  Verify that the export records the filter and row count and that an account without a
  staff role cannot open the report or download the CSV.

#### 15.6 Specimen counts above plan

- **Who and why.** Staff comparing registrations with the study plan need to find counts
  above plan without reading every cell. The [Visits report tests](../distribution/tests/test_visit_report.py)
  show **Complete** at Baseline for both SYN-C (two plasma specimens expected, two
  registered) and SYN-D (two expected, three registered).
- **Filter.** On the Visits report, **Above expected** under **Completeness** lists a
  participant once if any displayed visit has more registered primary specimens of an
  expected type than the current plan calls for. The report and CSV compare each type
  separately and keep the visit’s status even when another type is missing.
- **Done means.** At both Baseline and Month 6, plan two plasma specimens and one serum
  specimen. Register these synthetic primary specimens.

  | Participant | Baseline plasma | Baseline serum | Month 6 plasma | Month 6 serum |
  |---|---|---|---|---|
  | SYN-EXACT | 2 | 1 | 2 | 1 |
  | SYN-MIXED | 3 | 0 | 2 | 1 |
  | SYN-TWICE | 2 | 2 | 3 | 1 |

  As a viewer, choose **Above expected**. With **All visits**, the report and CSV show
  SYN-MIXED and SYN-TWICE once each, in that order, with both visit columns. Baseline alone
  gives the same participants. SYN-MIXED remains Incomplete and SYN-TWICE Complete at
  Baseline. Month 6 alone gives only SYN-TWICE. Adding a plasma aliquot to SYN-EXACT at
  Baseline must leave the results unchanged.
  Verify the export records the filter and row count and that an account without a staff
  role cannot open the report or download the CSV.

#### 15.7 Specimen types outside the visit plan

- **Who and why.** Staff reconciling registrations after a plan change need to see which
  specimens arrived under the earlier plan even when their types are no longer expected.
- **Report.** After the expected counts in each visit cell, show **Outside current plan**
  for any other types of primary specimens registered to that participant and visit.
  Show each type code and its count in the report and CSV. In the report, link each
  count to the matching primary specimens as in 15.3. Omit the group when empty.
  Only expected types determine completeness and **Above expected**.
- **Done means.** At Baseline, plan two plasma specimens and one serum specimen.
  Register the synthetic primary specimens below, then have a manager revise Baseline
  to expect only one serum specimen. As a viewer, compare the report and CSV.

  | Participant | Plasma | Serum | Expected types after revision | Outside current plan |
  |---|---|---|---|---|
  | SYN-A | 2 | 0 | None · SERUM 0/1 | PLASMA 2 |
  | SYN-B | 3 | 1 | Complete · SERUM 1/1 | PLASMA 3 |
  | SYN-C | 0 | 2 | Complete · SERUM 2/1 | Omitted |

  Only SYN-C matches **Above expected**. The plasma link for SYN-A opens exactly two
  primary specimens even after one yields an aliquot. Verify the export records the
  selection and row count and that an account without a staff role cannot open the
  report or download the CSV.

#### 15.8 Find visits with types outside the plan

- **Who and why.** Staff reviewing a plan change need to find participants with specimen
  types outside the current plan (15.7), regardless of whether a visit is complete.
- **Filter.** On the Visits report, **Outside current plan** under **Completeness**
  lists a participant once if any displayed visit shows that group. Check each visit against
  its own current plan. Only primary specimens count. Keep the same columns, counts, links
  and statuses. The audited CSV includes the same participants in the same order.
- **Done means.** Plan two plasma specimens and one serum specimen at both Baseline and
  Month 6. Register these synthetic primary specimens.

  | Participant | Baseline plasma | Baseline serum | Month 6 plasma | Month 6 serum |
  |---|---|---|---|---|
  | SYN-A | 2 | 0 | 2 | 0 |
  | SYN-B | 3 | 1 | 2 | 1 |
  | SYN-C | 0 | 2 | 2 | 1 |
  | SYN-D | 0 | 1 | 2 | 0 |

  Have a manager revise Baseline to expect only one serum specimen and Month 6 to expect
  only two plasma specimens. As a viewer, choose **Outside current plan**. Baseline alone
  should list SYN-A and SYN-B. Month 6 alone should list SYN-B and SYN-C. With **All visits**,
  the report and CSV should show SYN-A, SYN-B and SYN-C once each in that order, with both
  visit columns. SYN-B and SYN-D both show **Complete** at both visits, but only SYN-B has
  types outside the plan. Verify that the export records the filter and row count and that
  an account without a staff role cannot open the report or download the CSV.

#### 15.9 Differences from the visit plan

- **Who and why.** Staff reconciling registrations with a study plan need one list of
  participants even when the same visit has both extra plasma and missing serum.
- **Filter.** On the Visits report, **Any difference from plan** under **Completeness**
  includes a participant once if any displayed visit matches **Incomplete or none**,
  **Above expected** or **Outside current plan**. Compare primary specimens by type
  against each visit’s current plan. Keep the existing statuses, counts and links.
  The audited CSV uses the same selection and order.
- **Done means.** Plan two plasma specimens and one serum specimen at both Baseline and
  Month 6. Register these synthetic primary specimens.

  | Participant | Baseline plasma | Baseline serum | Month 6 plasma | Month 6 serum |
  |---|---|---|---|---|
  | SYN-A | 1 | 1 | 2 | 0 |
  | SYN-B | 2 | 1 | 3 | 0 |
  | SYN-C | 2 | 1 | 2 | 1 |
  | SYN-D | 3 | 0 | 0 | 0 |
  | SYN-E | 2 | 1 | 2 | 0 |

  Have a manager revise Month 6 to expect only two plasma specimens. As a viewer, choose
  **Any difference from plan**. Check the report and CSV in ascending participant order.

  | Visit selection | Participants |
  |---|---|
  | Baseline | SYN-A, SYN-D |
  | Month 6 | SYN-B, SYN-C, SYN-D |
  | All visits | SYN-A, SYN-B, SYN-C, SYN-D |

  SYN-D appears once even with differences at both visits. SYN-C stays **Complete** at
  Month 6 with serum outside the plan. After splitting one of SYN-E’s plasma specimens
  into aliquots, repeat the search and verify that SYN-E still matches none of the three
  selections. Verify that the export records the filter and row count and that
  an account without a staff role cannot open the report or download the CSV.

#### 15.10 Specimens without a study visit

- **Who and why.** Staff investigating a shortfall on the Visits report need to find
  specimens registered without a link to a planned visit. As the
  [Visits report tests](../distribution/tests/test_visit_report.py) show, a specimen
  labelled Month 6 can predate the plan. **Visit label** finds both typed and assigned
  labels. **Study visit** finds specimens linked to a particular visit.
- **Filter.** On the Specimens register, **No study visit** under **More filters** matches
  specimens with no visit link, whether the label is blank or filled in. Specimens linked
  to retired visits stay linked. **Any study visit** adds no restriction. Choosing a
  specific visit together with **No study visit** gives an error. Saved searches, CSV
  exports and the specimen list API use the same filter. Visit counts stay unchanged.
- **Done means.** For one synthetic participant and collection, register a primary plasma
  specimen with the typed label Month 6. Then plan a Month 6 visit expecting two plasma
  specimens. Register a second primary with both visit fields blank and a third linked to
  Month 6. Split the first specimen into aliquots. As a viewer, filter to that collection,
  participant and **Primary specimens**. Check the register and CSV in specimen ID order.

  | Additional filters | Primary specimens |
  |---|---|
  | Visit label = Month 6 | First and third |
  | Study visit = Month 6 | Third |
  | No study visit | First and second |
  | No study visit and Visit label = Month 6 | First |

  Save the search that returns the first two specimens. After a manager retires Month 6,
  reopen the search and use the same filters in the API. Verify that the same two IDs
  appear in the register, CSV and API and that the Visits report still shows one of two
  plasma specimens. Check that the export audit records the filter and row count and
  that an account without a staff role cannot read the results.

#### 15.11 Study and visit codes in the Specimens CSV

- **Who and why.** Staff comparing a specimen list with a study’s visit plan need to
  tell which visit each row belongs to. Staff can type the same label as a planned visit, and
  [two studies can use the same visit code](../distribution/tests/test_study_visits.py)
  for the same collection at different times.
- **Export.** The [Specimens CSV](../specimens/exports.py) lists `visit_study_code` and
  `visit_code` after `visit_label`. Use the linked visit and its study, even if a different
  study now governs the collection. Renaming or retiring a visit leaves both codes and
  the recorded label intact. Leave both codes blank for an unlinked specimen. Keep the
  remaining columns in their existing order. Imports, visit counts and shipment manifests
  stay unchanged.
- **Done means.** For one synthetic participant and collection, register a specimen
  with the typed label Month 6. Link the collection to study SYN-A, plan Month 6 with
  code M6, register a second specimen at that visit and take one aliquot from it.
  Rename the visit “Six months” and retire it. End the collection’s link to SYN-A and
  link it to SYN-B. Plan Month 6 with code M6 in SYN-B and register a specimen there.
  As a viewer, filter by participant and export in specimen ID order.

  | Row | `visit_label` | `visit_study_code` | `visit_code` |
  |---|---|---|---|
  | Typed label | Month 6 | Blank | Blank |
  | SYN-A primary | Month 6 | SYN-A | M6 |
  | Its aliquot | Month 6 | SYN-A | M6 |
  | SYN-B primary | Month 6 | SYN-B | M6 |

  Check that the four IDs match the register, the export audit records the viewer,
  participant filter and row count, and an account without a staff role cannot download the file.

#### 15.12 Study visit column on the Specimens register

- **Who and why.** Staff can filter the [Specimens register](../specimens/templates/specimens/specimen_list.html)
  by one study visit. When selecting rows across visits, they need to distinguish
  specimens with the same **Visit label**. In the [test for a change of study](../distribution/tests/test_study_visits.py),
  all four rows say Month 6. Only three have a visit link, and two studies use M6.
- **Column.** **Study visit** starts hidden under **Columns**, even for existing
  layouts. It shows the linked visit’s study code and visit code together, even after a
  rename, retirement or change of study, as in the
  [Specimens CSV](#1511-study-and-visit-codes-in-the-specimens-csv). A dash (—) means
  the specimen has no visit link. **Visit label** remains available separately.
- **Done means.** Use the four synthetic specimens from 15.11 after the collection changes
  studies. As a viewer with a saved layout, filter by participant and sort by specimen ID.
  Check that **Study visit** starts hidden, then show it beside **Visit label**.
  All four visit labels still read Month 6. The typed label has a dash in **Study visit**,
  the primary specimen and its aliquot both show `SYN-A · M6`, and the last row shows
  `SYN-B · M6`. Select the two SYN-A rows and check that **Print labels** previews only
  those two specimen IDs. An account without a staff role cannot open the register.

#### 15.13 Specimens without a participant

- **Who and why.** Staff checking a visit can find more primary specimens in the register
  than the [Visits report](../distribution/governance_lists.py) counts. A specimen can
  have a study visit but no participant. The [Participant code filter](../specimens/list_forms.py)
  finds a specific code. Leaving it blank includes specimens both with and without codes.
- **Filter.** Offer **No participant** under **More filters** on the Specimens register.
  Match specimens with no participant, whether or not they have a study visit. Combining
  **No participant** with a **Participant code** gives an error. Saved searches, CSV
  exports and the specimen list API use the same selection. Keep visit counts unchanged.
- **Done means.** Plan Month 6 for two primary plasma specimens per participant. Register
  one at Month 6 for SYN-A and another at Month 6 without a participant. Take an aliquot
  from the second specimen. Register a third primary without a participant or visit.
  As a viewer, choose **No participant** and check the register and CSV in specimen ID order.

  | Additional filters | Matching specimens |
  |---|---|
  | None | Second primary, its aliquot and third primary |
  | Study visit = Month 6 | Second primary and its aliquot |
  | Study visit = Month 6 and Primary specimens | Second primary only |

  Reopen the last selection as a saved search and repeat it through the API. Both return
  only the second primary. The Visits report still shows one of two for SYN-A. Verify
  that the export audit records the filters and row count and that an account without
  a staff role cannot read or export the results.

### Later: specimen data for recipients

A recipient needs to know how each specimen it receives was collected, processed and checked.
The manifest lists accession, type, container, quantity and unit and study, a working default
above, and 8.4 and 9.1 leave quality control results and other identifiers off it. Since
milestones 8 and 9 the product keeps the additive, collection and processing methods, visit,
procedure reference and quality control results. ISBER Best Practices, 5th ed., L4.1, p. 178
lists the additive or preservative, the extraction or processing method, the container type and
quality attributes such as hemolysis, concentration and freeze-thaw cycles among the data that
can be added to the manifest or provided to the recipient separately, and K4.2.2, p. 172 asks
repositories to decide for each approved request which data fields are transferred, so that
data distribution stays in line with consent. A data file built at dispatch from elements staff
choose, within what the agreement's data level allows and frozen like the manifest, would cover
it. It waits for the project owner's decision on what data leaves with a shipment.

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

### Exploring: instrument files, printers and automated stores

Milestone 12 reads one normalized scan file and prints PDF labels. Rack readers write their own
file layouts, label printers take their own command languages, and automated stores exchange
picking and storing orders with the inventory. Each needs sample files or the equipment to test
against, and a repository that uses it. ISBER Best Practices, 5th ed., J3.1.5, pp. 149–150 and
I3.16, p. 144 describe the labelling and data needs of automation. A trial of 14.3 with a real
institutional identity provider waits in the same way. Nothing here is scheduled.

### Exploring: collection kits

A repository that supplies collection sites prepares kits of labelled, empty containers, sends
them and later receives them filled. Kits would assign codes before material exists and track
containers that are not yet specimens, which the specimen model does not do; 9.1 identifiers and
8.2 incoming shipments cover the receiving end today. The workflow needs a collection site
willing to define it. Nothing here is scheduled.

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

- Read directly on 2026-12-18 for milestones 12 to 15, in the same two documents: ISBER Best
  Practices, 5th ed., I2.3.1, I3 introduction, I3.1, I3.2, I3.7.1–I3.7.3, I3.10, J3.1.1–J3.1.5 and
  J7.2 (on depletion alerts); NCI Best Practices for Biospecimen Resources, 4th ed., B.8.1.4, C.5.3,
  C.6.1.4–C.6.1.5 and C.6.3. Also NIST SP 800-63C-4 (July 2025), its landing page only, and the
  django-allauth OpenID Connect provider documentation. Both best-practice documents are voluntary
  guidance. Neither mentions pooling specimens, and no source read asks for email summaries.
  The Data Matrix encoder decision rests on a survey of encoders and a round-trip test made on
  2026-12-18 outside the repository. A prototype of the in-product encoder and two independent
  pure-Python encoders were run on 2,124 label codes from 1 to 32 printable characters. Each was
  decoded by `zxing-cpp` 3.2.2 with no failure, and the prototype's largest symbol was 24 × 24.
  Symbols, scan outcomes, field types, interface routes, token limits, the email summary and the
  visit report are product choices consistent with them. NCI C.6.1.4 also recommends
  project-based access control, which the product does not have; see Later.

- Read directly on 2026-12-15 for milestone 11 and specimen data for recipients, in the same two
  documents: ISBER Best Practices, 5th ed., I3.1, I3.7.1, I3.7.2, J3.1.3, J3.1.3.1, J7.3.1,
  G10, K4.2 and L4.1; NCI Best Practices for Biospecimen Resources, 4th ed., B.12.3,
  C.2.4.1.2 (the paragraph on aliquots), C.2.8.4 and C.6.2.1. Both are voluntary guidance. The
  recipe of a split of several parents, its limits, the import columns for a parent and the
  totals offered for comparison are product choices consistent with them.

- Read directly on 2026-12-14 for milestones 9 and 10, in the same two documents: ISBER Best
  Practices, 5th ed., H9, I3 introduction, I3.1, I3.2, I3.3 (to I3.3.1), I3.6, I3.7, I3.10,
  I3.12, I3.15, J3.1, J5, J8, K2.3, K3.1, K4 and L4.2–L4.3; NCI Best Practices for Biospecimen
  Resources, 4th ed., B.8.1.3–B.8.1.5, B.9.1, B.12.1.3, B.12.1.4, B.12.2 (first page),
  C.1.5.4–C.1.6.3, C.2.4.1.2 (introduction and C.2.4.1.2.2), C.2.8.3–C.2.9 and C.6.1–C.6.2.
  Both are voluntary guidance. Identifier kinds and their uniqueness, the five
  collection and processing details, the label for a location, the columns of the participant
  and consent files, review outcomes and disposal reason categories, the kinds of recipient
  report and end of use, and the transfer of a unit's racks are product choices consistent with
  them.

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
| Federated sign-in | [NIST SP 800-63C-4 (July 2025)](https://csrc.nist.gov/pubs/sp/800/63/c/4/final); [OpenID Connect Core 1.0](https://openid.net/specs/openid-connect-core-1_0.html) |
