---
date: 2026-12-06
type: fixed
impact: medium
title: Catch overlong probe positions and notes in logger files
area: Temperature readings
link: equipment:import-list
---
When a probe position exceeds 80 characters or a note exceeds 4,000, Upload readings now shows the row and column to correct. If a file you checked before this change may have exceeded either limit, upload the original CSV again before recording it. Its saved preview may already contain shortened text.
