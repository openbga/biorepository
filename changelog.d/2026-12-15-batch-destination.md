---
date: 2026-12-15
type: changed
impact: medium
title: Save large batches into a box faster
area: Specimens
link: specimens:specimen-list
pr: 186
---
Store, check in or relocate up to 200 specimens into one box with fewer waits for the database. Each specimen keeps its own movement, custody and audit entries. If any row fails, the entire batch stays unchanged.

## Technical notes

The application locks the destination hierarchy and reads its latest move once per batch. Each row still locks its positions and claims, verifies the target box and checks the recorded times. No migration or setting change is needed.
