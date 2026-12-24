---
section: Security
---

- **A command no longer replaces a file of a capsule under a legal hold or WORM lock** (experimental).
  `nova validate --schemas --write` left the hold unread and rewrote `tool-calls.jsonl`; it is now
  refused (exit 1), and each write appends one `capsule.rewrite` entry to the audit log. Also refused,
  with nothing written: a second `nova ledger anchor` or `nova evidence attest-replay --anchor` (exit 1);
  `nova export-aibom`, `nova aibom generate --force`, `nova export-hipaa-proof`, `nova export-c2pa`,
  `nova export-system-card`, `nova lineage export-prov` and `nova energy attest` when their default file
  is already in the capsule; an output option of any command that names an existing file of the capsule;
  and `nova eval import-inspect` over an existing dataset facet (exit 2). `POST /api/aibom/generate`
  with `force` answers 409. A comment, a score or a file that is not there yet is still added. For an
  export, name a path outside the capsule with `--output`.
