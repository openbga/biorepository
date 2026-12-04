---
date: 2026-12-04
type: fixed
impact: medium
title: Check CSV timestamps when clocks change
area: Imports
---
Specimen and temperature-reading imports flag a local time that occurs twice or was skipped in the repository’s time zone. For a repeated time, include the UTC offset from the source record. For a skipped time, check the source timestamp and upload the corrected file.
