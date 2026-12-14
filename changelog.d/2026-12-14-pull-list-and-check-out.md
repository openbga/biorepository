---
date: 2026-12-14
type: added
impact: high
title: Print a pull list and check out several confirmed specimens at once
area: Specimens
link: specimens:specimen-list
pr: 147
---
Tick up to 200 stored specimens on the Specimens register and choose Print pull list to see them in walking order, with the reason any of them cannot be checked out, and download the list as a PDF before going to the freezer. After the pull, choose Record check-out, tick each specimen you took and record one check-out for them: each specimen gets its own check-out in its history. If a specimen is not ticked or is refused, nothing is saved and the form names it.

## Technical notes

Migration `specimens.0005_pull_list_output` adds the "Pull list printed" kind to the output record choices; it changes no table or data. Each pull list PDF download is recorded as an output record and an audit event (`specimens.pull_list_printed`).
