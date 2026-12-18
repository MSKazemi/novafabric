---
section: Security
---

- **Inspect log import masks secret-shaped names and ids.** Metric names (both importers) and, for
  `.eval` archives, sample ids, uuids, member names, field names, run status and error messages are
  now passed through the secret scanner's rules before they are written or shown. Names that mask to
  the same string are numbered instead of replacing one another. Capsules imported earlier are not
  rewritten: check them if a log may have held a credential. Experimental; see
  `docs/inspect-eval-logs.md`. Tests: `tests/eval/test_inspect_import_secrets.py`.
