---
date: 2026-12-22
type: added
impact: high
title: Read specimen lists and box positions from a script
area: Access tokens
link: account_tokens
---
Your personal access tokens can now read filtered pages of specimens and see which box positions are free, blocked or occupied. Review your tokens in the account menu and revoke any you no longer need.

## Technical notes

Use GET /api/v1/specimens/ for lists, /api/v1/boxes/<code>/ for box grids and /api/v1/openapi.json for the interface description. Follow each next link unchanged with the same token. The cryptography package already installed for sign-in is now a direct dependency for encrypted page links.
