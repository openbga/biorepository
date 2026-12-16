---
date: 2026-12-15
type: added
impact: high
title: Import and find specimens by collection and processing details
area: Specimens
link: specimens:specimen-list
pr: 185
---
Include method codes, additive, procedure reference and visit label in a specimen file. Filter the register by method, additive or visit and export the matching details. When choosing specimens for a request, managers can see the details beside the stock count. The eligibility checks stay the same.

## Technical notes

The original thirteen headers still work. The specimen CSV adds five fixed columns after registration_occurred_at_utc, before any identifier columns. Import previews use version 5. Older workers refuse a newer preview. Return to the current version to review and register it.
