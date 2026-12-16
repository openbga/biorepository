---
date: 2026-12-15
type: added
impact: high
title: Record reports from recipients and update the next reporting date
area: Agreements
link: distribution:recipient-report-list
pr: 178
---
Managers and administrators can record a use report, publication, data return or other report on an executed agreement. Set or clear its next reporting date at the same time. Corrections preserve the earlier report and files. All staff can filter Recipient reports by agreement, kind and date received and export the current versions as CSV.

## Technical notes

Apply distribution migration `0010_recipient_reports` before starting the new code. It creates append-only report versions and attachment links and adds a report event to agreement history. Keep the migrated schema if rolling back application code once reports exist. The full demonstration separates the reporting deadline on AG-000002 from the near-expiry example.
