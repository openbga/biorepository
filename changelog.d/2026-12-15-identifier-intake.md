---
date: 2026-12-15
type: added
impact: high
title: Record other specimen identifiers during intake and splitting
area: Specimens
link: specimens:specimen-create
pr: 181
---
Record identifiers already printed on a container or sender’s list while registering a specimen. The CSV template includes optional columns for each active identifier kind. Check the values in the import preview and use them to find registered specimens from the top bar. Each new aliquot or derivative can receive its own identifier at the split.

## Technical notes

The optional `identifier_CODE` columns follow specimen export naming. Previously validated imports can still be committed. New previews keep each supplied identifier and kind revision so a changed kind blocks the whole import. The specimen and its identifiers commit together. Before rolling back to code that does not read these columns, handle pending imports or let their 24-hour validation window expire.
