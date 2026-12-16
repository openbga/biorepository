---
date: 2026-12-15
type: added
impact: high
title: Correct incoming receipts by version and print the verification report for the sender
area: Incoming shipments
pr: 175
link: distribution:incoming-shipment-list
---
Managers can correct an incoming shipment's receipt with Correct receipt: the correction is saved as a new version with a reason, and the earlier version and its verification stay in the history. A correction to the sender, the sender's reference, a count or the files must be verified again and reopens a closed shipment. Once a shipment is closed, Print report produces a verification report for the sender (receipt, counts, condition, the verification and who made it, discrepancies and resolutions, no participant codes); each report generated is recorded and nothing is emailed. Close shipment is now disabled, with the reason beside it, until the shipment is ready to close.

## Technical notes

Apply distribution migration 0007. It adds a version number, the version it replaced and the reason to incoming receipts (still append-only), the verification a correction carried forward to incoming verifications, and the verification report kind to output records. Recording, resolving, closing, correcting and linking specimens now lock the shipment row on its own, so an action that waited for a correction sees the corrected receipt.
