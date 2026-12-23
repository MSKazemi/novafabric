---
section: Added
---

- **`nova verify --json bundle.zip` reports an Evidence Bundle as JSON, and an archive from a newer ZIP version names
  the entry it refused.** `--json` on a `.zip` used to be a usage error (exit 2). It now prints one object
  (`kind: "evidence_bundle"`, `valid`, the modified, missing and unlisted members, the signature and timestamp
  results, and `seal_notes` for what a capsule's seal does not cover; a bundle that cannot be read at all gives `valid: false`, `error` and `member`). Exit codes are the same as
  without `--json` (0 verified, 1 refused); `--json` with `--ca-bundle` or `--seal-config` on a bundle is still exit 2.
  The text report now also names the entry of a newer-version archive.
