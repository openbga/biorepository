---
date: 2026-12-15
type: added
impact: high
title: Transfer a storage unit’s contents and bring them back
area: Storage
link: storage:transfer-list
pr: 176
---
Select Transfer contents on a storage unit to move up to 200 racks or shelves together. Check the destination, its storage conditions and the proposed slots before saving. The transfer records every move with its contents. Open it under Storage transfers to return all or part of the group and see which original slots are free.

## Technical notes

Apply storage migration 0003 before serving the new version. It adds the transfer record and append-only links to existing container move events. Reversing the migration drops the grouping and return history. The underlying moves remain.
