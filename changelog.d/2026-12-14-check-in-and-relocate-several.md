---
date: 2026-12-14
type: added
impact: high
title: Check in and relocate several specimens into one box at once
area: Specimens
link: specimens:specimen-list
pr: 164
---
Tick specimens on the Specimens register and choose Check in specimens to a box to put up to 200 checked-out specimens back into one box with one save, answering whether a thaw was observed for each (or giving them all the same answer), or Relocate specimens to a box to move stored specimens into one box, for example to consolidate part-empty boxes. Positions are proposed in the box's fill order and can be changed before saving. Each specimen gets its own check-in or relocation in its history; if one specimen is refused, nothing is saved and the form names it. Record check-out from a pull list now also refuses a save that leaves out one of the pull list's specimens, and names it.

## Technical notes

The container command (Dockerfile and `compose.yaml`) now starts Gunicorn with `--limit-request-line 8190`, its maximum, so a selection of 200 specimens passed in the URL reaches the application instead of being refused with 400 "Request Line is too large". Deployments that start Gunicorn with their own command should add the same option. No migration.
