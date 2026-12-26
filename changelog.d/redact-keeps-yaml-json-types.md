---
section: Fixed
---

- **A masked whole value in a capsule's YAML or JSON file is quoted, so it stays a string.** The
  marker starts with `[`, so a secret that was a whole value in `capsule.yaml`, `env.lock` or
  `replay.yaml` was read back as a list, and a masked number left a JSON file unparseable. The
  repair only adds quotes to the redacted text; where that is not enough (a secret that spans lines,
  a document over 128 KiB) the redacted text is kept and the file may not parse. It applies to
  `nova redact`, the dashboard's redaction, capture's secret scan, the standalone proxies and the
  redacted config copy in a backup. Capsules already written this way are not repaired: see
  [`nova redact`](docs/cli-reference.md#nova-redact-capsule).
