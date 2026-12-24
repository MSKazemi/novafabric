---
section: Security
---

- **`nova consent record` and `withdraw`, and the `--write` of `nova insurance`, `nova provenance` and
  `nova science`, follow legal holds and WORM locks and leave an audit entry** (experimental). They
  change `capsule.yaml` in place, so they are now refused, with the exit code they use for a sealed
  capsule, while a legal hold is active in any registry, a WORM lock is on the run, or one of the two
  cannot be read. No flag overrides it. Each write appends one `capsule.rewrite` entry to the audit
  log; if the log cannot take the entry, the capsule is not changed.
