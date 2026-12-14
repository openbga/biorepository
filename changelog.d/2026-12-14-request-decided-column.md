---
date: 2026-12-14
type: changed
impact: low
title: See when each request was decided, and dates in register links must be YYYY-MM-DD
area: Requests
link: distribution:request-list
pr: 145
---
The Requests register has a Decided column, sortable and in the CSV export, with the latest decision's date and time; when you filter by decision date it shows the latest decision in that range, so you can see why a request matched. On Requests and Shipments, a decision or dispatch date in a link or address must be written as YYYY-MM-DD, and any other form shows an error instead of guessing the day and month; the date fields still rewrite what you type, including month-first dates, as YYYY-MM-DD. Sorting either register by a date puts the rows without that date last in both directions.

## Technical notes

The Requests CSV export gains a `decided_at` column (repository time, `YYYY-MM-DD HH:MM:SS`, empty when there is no decision), added as the last column after `created_at`, so the existing columns keep their positions.
