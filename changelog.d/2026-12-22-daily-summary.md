---
date: 2026-12-22
type: added
impact: high
title: Get a daily email when work is waiting
area: Email addresses
---
Open Email addresses in your account menu to turn on a daily summary for your verified primary address. Each nonempty dashboard queue has a count, the oldest age when available and a link to the list. You receive nothing on days when all queues are empty.

## Technical notes

Apply accounts migration 0004. Configure outgoing mail and DAILY_SUMMARY_ORIGIN, then schedule python manage.py send_daily_summaries once a day. See Daily staff summaries in docs/operations.md.
