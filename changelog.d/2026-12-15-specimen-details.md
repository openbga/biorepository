---
date: 2026-12-15
type: added
impact: high
title: Record collection and processing details
area: Specimens
link: specimens:specimen-create
pr: 184
---
Choose collection and processing methods and an additive or preservative when registering a specimen. Add a procedure reference and visit label if known. Each new aliquot or derivative keeps its own details. Managers can correct one record with a reason and see the earlier values in its history.

## Technical notes

Apply specimens migration 0007 to add three catalogues and five optional fields. Existing records start with no values. Reversing the migration drops the new fields and catalogues. Reopen any registration, correction or split forms started on the previous version. Older workers cannot save a split that would omit inherited details or the procedure reference. Keep the migration applied on a code rollback.
