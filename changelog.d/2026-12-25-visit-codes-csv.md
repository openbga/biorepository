---
date: 2026-12-25
type: added
impact: medium
title: Identify study visits in the Specimens CSV
area: Specimens
link: specimens:specimen-list
---
Use the study and visit codes beside the recorded label to tell visits apart, even when two studies use the same visit code. Both codes are blank for specimens without a visit link.

## Technical notes

The Specimens CSV adds visit_study_code and visit_code after visit_label. If you read columns by position, allow for two more columns before identifiers and specimen fields.
