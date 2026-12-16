---
date: 2026-12-16
type: fixed
impact: low
title: Keep register date limits and CSV sorting consistent
area: Requests
link: distribution:request-list
pr: 194
---
Direct CSV downloads from Requests, Shipments and Returns use the register's default order when the link has no sort. Register links that stop at a specific time require a UTC offset so the limit is clear even when the clocks change.
