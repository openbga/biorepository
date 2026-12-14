---
date: 2026-12-13
type: added
impact: high
title: Draw random location checks across storage
area: Location checks
link: quality:location-check-list
pr: 140
---
Check that specimens are where the inventory says by sampling across storage instead of one whole box. Under Quality, New location check draws 1 to 200 stored specimens at random from all storage or from chosen storage units, optionally only those registered on or after a date, and freezes where each one should be; print the list in location order to take to the freezers. A check can be cancelled with a reason and keeps its draw, and the Location checks register exports to CSV.

## Technical notes

Migration `quality.0004_location_checks` adds two append-only tables, `quality_locationcheck` and `quality_locationcheckfinalization`, protected by the history triggers. Recording results and completing a check come in a later release.
