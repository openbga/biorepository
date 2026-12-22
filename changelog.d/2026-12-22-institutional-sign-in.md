---
date: 2026-12-22
type: added
impact: high
title: Sign in with your institution
area: Sign in
---
If your repository offers institutional sign-in, choose your institution on the sign-in page.
The first sign-in links your verified institutional email to your existing staff account.
Your local password, second factor and permissions stay the same.

## Technical notes

Install the locked dependencies and run migrate to add django-allauth’s socialaccount tables.
Leave OIDC_PROVIDERS unset to keep local sign-in only. See Institutional sign-in in
docs/operations.md for provider configuration and unlinking.
