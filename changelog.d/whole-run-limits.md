---
section: Changed
---

- **A shared `nova serve` also limits the routes that load a whole run.** Diagnose, the four replay
  routes, validate, the system card, the assurance report, evidence completeness and export, and the
  PROV, AI-BOM, RO-Crate and C2PA exports answer **413** when a run exceeds the limits the run detail
  is held to (100,000 model-call and tool-call records, 60,000,000 bytes of record files, 2,400,000
  parsed values or 100 levels of nesting, unless set with the `--max-diff-*` options or
  `NOVA_SERVE_MAX_DIFF_*` variables). **This is a change of default behaviour there:** such a run was
  processed before. Raise the limit, or use the `nova` command line, which has none. A local loopback
  server has no default limit.
