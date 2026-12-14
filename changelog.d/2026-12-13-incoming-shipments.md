---
date: 2026-12-13
type: added
impact: high
title: Record incoming shipments from collection sites
area: Incoming shipments
link: distribution:incoming-shipment-list
pr: 141
---
In Distribution → Incoming shipments, staff can record a delivery's arrival time in repository time, its counts, condition and supporting files (up to 10 MiB each and 11.5 MiB together per save by default). Staff with read access can open the receipt and its history, or filter the register and export a CSV.

## Technical notes

Apply distribution migration 0004 to add incoming shipments, their append-only receipts and links to stored attachments. The database refuses deleting an incoming shipment and refuses changing or deleting a receipt or attachment link. The combined file limit is `MAX_REQUEST_BODY_BYTES` less 512 KiB.
