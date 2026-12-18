---
section: Changed
---

- **A shared `nova serve` also limits what a comparison parses.** `GET /api/diff` answers **413** when the
  two runs' model-call and tool-call files, `capsule.yaml` and `env.lock` would parse into more than
  2,400,000 values (counted before parsing), nest more than 100 levels, or include a `capsule.yaml` or
  `env.lock` larger than 4,000,000 bytes. `GET /api/runs/{run_id}` holds `capsule.yaml` to the same
  manifest, value and depth limits. **This is a change of default behaviour there:** such content was read
  before. A local loopback server has no default limit, and `nova diff` has none. New options
  `--max-diff-values`, `--max-diff-depth` and `--max-diff-manifest-bytes`, and the variables
  `NOVA_SERVE_MAX_DIFF_VALUES`, `NOVA_SERVE_MAX_DIFF_DEPTH` and `NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES`,
  are honoured in both (#270).
