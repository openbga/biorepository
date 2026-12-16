---
date: 2026-12-16
type: added
impact: high
title: Import an existing specimen inventory with its lineage
area: Imports
link: specimens:import-list
---
Name a parent row when importing an aliquot or derivative. Check counts and exact amounts in Inventory totals before registering the file. The parent’s history records the import without deducting an amount.

## Technical notes

The specimens migration adds a reference to the validated import on derived records and requires those derivations to record zero consumption. Apply migrations before importing lineage. After an import with lineage commits, keep the new schema when rolling application code back because the old schema requires positive consumption on every derivation.
