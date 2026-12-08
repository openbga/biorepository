---
date: 2026-12-08
type: fixed
impact: medium
title: Flag excess timestamp precision in CSV imports
area: CSV imports
link: specimens:import-list
---
Specimen and temperature-reading imports now flag timestamps with more than six fractional digits. The validation result identifies the row and column to check before you can register specimens or record readings from the file.
