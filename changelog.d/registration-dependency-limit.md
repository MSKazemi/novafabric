---
section: Changed
---

- **A spec registered over HTTP may declare at most 10,000 dependencies** *(experimental)*.
  `POST /v0/assets`, `POST /api/assets` and `POST /api/assets/register-from-yaml` refuse more: the
  rows are written in one transaction while the server answers nothing else. `nova register` on the
  host has no such limit.
