---
date: 2026-12-15
type: added
impact: high
title: Link specimens to the incoming shipment they arrived in
area: Incoming shipments
pr: 169
link: distribution:incoming-shipment-list
---
When you register a specimen or commit an import, you can name the open incoming shipment the specimens arrived in. The shipment's record lists the specimens registered from it beside the expected and received counts and has a Register specimen button, and each specimen record links back to its shipment.

## Technical notes

Apply distribution migration 0005. It adds append-only links from incoming shipments to specimens, each specimen in at most one shipment, and allows a Closed status for incoming shipments. No step closes a shipment yet. A link is saved in the same transaction as the registration or import commit, and a shipment that is not open is refused.
