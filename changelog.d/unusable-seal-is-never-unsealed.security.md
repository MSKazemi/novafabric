---
section: Security
---

- **A file, a link or an unreadable entry at `.seal` no longer reads as "not sealed"** (works today).
  `nova seal sign --backend sigstore` signed a capsule with a dangling link at `.seal`. A key rotation in
  the accountability ledger that names no seal was accepted for a capsule with a file or such a link there,
  in-toto statements were made about it, and a retention sweep took its age from the editable
  `capsule.yaml`. Readers of the signed manifest fell back to that copy too. They now refuse or
  count the capsule as sealed. The proof card, the MCP server's `list_capsules`, the ISO 42001 period
  export and the safety case agree. The dashboard's verify route no longer answers 404 when `capsule.yaml`
  is gone and `.seal` is not a directory.
- **Reports that do not check the seal refuse a capsule whose `.seal` cannot be read** (works today), for
  example `nova cost estimate`, `nova media list`, `nova graph agent` and `nova kg ingest`. They read past a
  file or link at `.seal` with exit 0. See [the reference](docs/cli-reference.md#empty-or-damaged-capsules-works-today).
