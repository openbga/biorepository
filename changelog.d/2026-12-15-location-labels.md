---
date: 2026-12-15
type: added
impact: high
title: Print location labels and open a box grid by its code
area: Storage
link: storage:box-list
pr: 179
---
All staff can preview and print location codes from a storage unit, rack, shelf or box. Select several rows in Boxes or Racks and shelves to print up to 200 labels in one PDF. Type or scan the full value in ID or code in the top bar. The search checks specimen IDs, then current identifiers, then location codes. A box opens at its grid. If several locations match, choose one from the list. The search and tools now wrap before they cover a menu.

## Technical notes

No migration or new dependency. Location labels use the configured specimen label stock and Code 128 renderer. A code over 32 characters or too wide for the stock blocks the whole download. Each successful PDF records its codes, count, stock and template version in the print history. Physical scanning has not been tested.
