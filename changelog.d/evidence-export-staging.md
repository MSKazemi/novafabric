---
section: Security
---

- **A server export that is killed no longer leaves a copy of the capsule in the temporary folder**
  (works today). The dashboard's cart and single-run exports and `POST /v0/evidence` now work in
  `.export-staging/` (mode `0700`) inside the evidence folder. The next export there, or the next
  start of `nova serve`, removes what a killed one left and does not touch a running export. A
  finished cart bundle that the audit log already names is moved into place instead. `nova
  export-evidence` still uses the temporary folder.
