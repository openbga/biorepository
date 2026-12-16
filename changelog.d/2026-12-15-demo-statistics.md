---
date: 2026-12-15
type: fixed
impact: low
title: Avoid long pauses while loading the full demonstration
area: Demonstration
pr: 188
---
A new full demonstration refreshes the database’s estimates of the number of storage records. This avoids long pauses when older estimates describe empty tables.

## Technical notes

After creating the synthetic specimens, `seed_demo --full` runs PostgreSQL `ANALYZE` on the movement, location and specimen tables before building the excursion history. Plain seeding and a repeat run against an existing full demonstration skip this step. No new setting or migration is needed.
