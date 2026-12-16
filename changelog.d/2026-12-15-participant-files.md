---
date: 2026-12-15
type: added
impact: high
title: Check and import participant codes from a CSV file
area: Distribution
link: distribution:participant-file-list
pr: 177
---
Administrators and managers can open Participant files under Distribution to check up to 1,000 coded participants at once. Review repeated and invalid codes by row, see which codes are already present and commit all new codes together. Each file keeps its results and links to the participant records.

## Technical notes

Apply distribution migration 0008 for the participant file register and its immutable validation, commit and row links. Reversing it drops that history. Participant catalogue entries remain.
