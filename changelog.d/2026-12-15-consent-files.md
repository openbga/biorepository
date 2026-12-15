---
date: 2026-12-15
type: added
impact: high
title: Import first consent decisions for coded participants
area: Distribution
link: distribution:participant-file-list
pr: 182
---
Managers and administrators can check up to 1,000 consent decisions in a CSV file before saving them together. Each decision keeps the file name, row and reason. The preview flags participants who already have a record for the study. Record changes or withdrawals individually. Allocation lists now omit specimens whose participants refused consent in a governing study.

## Technical notes

Apply distribution migration 0008 to retain the links between file rows and consent records. Reversing it drops those links. The consent records remain.
