---
date: 2026-12-15
type: added
impact: high
title: Find and export quality control results, and see them when allocating
area: Quality control results
link: quality:result-list
pr: 171
---
A new Quality control results register under Quality lists every result recorded on a specimen. Filter by test, specimen type, measurement date or a value range within one numeric test and unit, and export the results to CSV; every staff role can read and export. When allocating specimens to a request, each candidate now shows its latest result per test beside its amount and the specimens left; results are for information and never change which specimens can be allocated.

## Technical notes

No migration. CSV exports are audited as `quality.control_results_exported`. On a fresh `seed_demo --full`, the approved request awaiting allocation asks for Cohort A plasma, and its first candidate that can be allocated carries a hemolysis grade; an existing demonstration gets them at its next reset.
