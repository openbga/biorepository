---
date: 2026-12-18
type: added
impact: medium
title: Print Data Matrix labels
area: Specimens
link: specimens:specimen-list
---
On a specimen or location label preview, choose Data Matrix to print a square code alongside the specimen ID or location code. Code 128 is the default, and each download records which symbol you used.

## Technical notes

Set `LABEL_SYMBOLOGY=datamatrix` to preselect Data Matrix for specimen and location labels. ZXing-C++ is a test dependency only.
