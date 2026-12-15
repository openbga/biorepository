---
date: 2026-12-15
type: added
impact: high
title: Review collection retention and group disposal requests by reason
area: Collections and disposal
link: specimens:collection-list
pr: 180
---
Managers and administrators can record and correct collection reviews. The manager dashboard links to reviews due within 60 days, including past dates. A review leaves the specimens unchanged. When requesting disposal, staff can now select a reason category alongside the required explanation. Filter or export requests by category, with the original code and name retained on each request.

## Technical notes

Apply specimens migration `0006_retention_reviews_disposal_categories` before starting the new code. Existing requests and those filed from a withdrawal have no category. Only the synthetic demonstration supplies example categories or a next review date. Retain the migrated tables when rolling application code back after recording reviews.
