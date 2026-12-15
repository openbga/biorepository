---
date: 2026-12-14
type: added
impact: high
title: Define quality control tests and record their results on specimens
area: Quality control tests
link: quality:qc-test-list
pr: 165
---
Admins and managers define quality control tests under Setup, Quality control tests: a number with its unit (or no unit, for a ratio or index) and decimal places, or a choice from values you list. Staff record results from a specimen's new Quality control results section, with the value exactly as reported, when it was measured, the method and who performed it; the record shows the latest result per test with the full history. Managers correct or withdraw a result with a reason, keeping the earlier version, and results keep the unit or listed value they were recorded with.

## Technical notes

Migration `quality` 0006 adds the test catalogue, results and their append-only versions (protected by the history trigger; tests and results refuse DELETE). `seed_demo --full` adds four synthetic tests with results on the DNA extracts and plasma, also on an existing full demonstration that lacks them.
