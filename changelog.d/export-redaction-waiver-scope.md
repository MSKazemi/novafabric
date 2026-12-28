---
section: Security
---
- **Waiving the redaction check over `nova serve` now needs the `operate` scope.** A body with
  `"allow_unsafe_skips": true` on the RO-Crate, audit-bundle or BagIt export route answers `403` to
  a `read` or `audit` token. The same exports without the field still need only `read`. Upgrade step:
  give a script that sends the field an `operate` token. The audit bundle's `409` now names the
  refused capsule, and after that refusal the console shows the command-line way to export it.
