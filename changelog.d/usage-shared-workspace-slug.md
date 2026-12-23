---
section: Security
---

- **Usage reports show a shared workspace slug to administrators and auditors only.** Usage is metered by workspace slug, so when two organizations use the same slug, `GET /v0/usage` and `GET /v0/usage/export` now leave its rows out for every other principal. To see those rows again, give the workspaces distinct slugs.
