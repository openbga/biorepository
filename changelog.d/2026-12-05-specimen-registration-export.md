---
date: 2026-12-05
type: added
impact: medium
title: Export when specimen registration occurred
area: Specimens
link: specimens:specimen-list
---
On Specimens, Export CSV now includes the time from the registration custody event. Compare it with the system recording time to identify a registration entered later.

## Technical notes

The final column, `registration_occurred_at_utc`, contains the event time in UTC or is blank when the event is missing. The existing `registered_at_utc` column keeps the system recording time.
