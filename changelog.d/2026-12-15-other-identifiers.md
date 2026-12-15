---
date: 2026-12-15
type: added
impact: high
title: Find a specimen by a barcode or sender's number it already carries
area: Specimens
pr: 174
link: specimens:specimen-list
---
Managers define identifier kinds, such as a container barcode or a sender's identifier, under Specimen catalogues, and say whether two specimens may share a value. On a specimen record, Add identifier records the value as printed, and a manager can end one with a reason, keeping it in the history. Find specimen ID in the top bar now tries the specimen ID first and then these identifiers: one match opens the record and several open the Specimens list. The Specimens search, an optional Other identifiers column and the CSV export cover them too.

## Technical notes

During an upgrade, a worker now refuses to register a specimen file validated by a newer import format. Deploy this check before enabling new columns. Apply specimens migration 0006. It adds the identifier kind catalogue and specimen identifiers. A partial unique index refuses a second current value of a kind with unique values, and a trigger allows an identifier row only to be ended, once. The specimen CSV export appends one `identifier_<KIND CODE>` column per identifier kind after its existing columns. The database checks the copied uniqueness setting against its kind. Reversing this migration discards the new records. Saved Specimens column layouts return to their defaults so the new column starts hidden.
