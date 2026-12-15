---
date: 2026-12-15
type: added
impact: high
title: Verify incoming shipments and resolve discrepancies before closing them
area: Incoming shipments
link: distribution:incoming-shipment-list
pr: 172
---
On an incoming shipment, record that you checked the containers and specimen labels against the sender's manifest, record each discrepancy by the sender's reference or the registered specimen, and resolve each with a reason. Close shipment is refused, naming what is still open, until the verification is recorded and every discrepancy is resolved. Nothing places a hold or changes a specimen by itself, and choosing a shipment that is no longer listed when registering now asks you to choose one of the open shipments listed.

## Technical notes

Apply distribution migration 0006. It adds append-only verification, discrepancy and resolution tables, protected by the history trigger. Recording, resolving and closing lock the shipment row, as linking a specimen does, and commit with their audit event.
