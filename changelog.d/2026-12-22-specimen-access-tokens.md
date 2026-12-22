---
date: 2026-12-22
type: added
impact: high
title: Look up a specimen from a script
area: Access tokens
---
Open Access tokens in your account menu to create a personal token for read-only specimen lookups. You can check when it was last used and revoke it. Administrators can revoke another person’s token with a reason.

## Technical notes

Apply accounts migration 0003_access_token before enabling the new pages. Forward the Authorization header over HTTPS to GET /api/v1/specimens/<specimen ID>/. See docs/workflows.md for the response and error codes.
