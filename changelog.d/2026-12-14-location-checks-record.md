---
date: 2026-12-14
type: added
impact: high
title: Record and complete random location checks
area: Location checks
link: quality:location-check-list
pr: 148
---
Complete check on an open location check records, for every sampled specimen, whether it was found at its position with a matching label, found at another position (and where), not found, or had a label unreadable or not matching, with an explanation for every discrepancy. If a sampled specimen, its box or a rack or shelf above it has moved since the draw, the form names the specimens so you can cancel the check and start a new one. Completing changes no location or stock; the record and the register show the results and the number of discrepancies, and a deviation can now link to a location check, which lists its deviations.

## Technical notes

Migration `quality.0005_deviation_location_check` adds a nullable `location_check` foreign key to `quality_deviation`. Completion results are stored in the existing `quality_locationcheckfinalization` row. The full demonstration seed adds a completed check with a linked deviation.
