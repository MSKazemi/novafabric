---
section: Added
---

- **`scripts/bench_serve_memory.py` measures the memory one request adds to `nova serve` when a run
  holds a large file** (works today). It covers the redaction proof, the secret scan, the cost report, a file in
  `outputs/`, evidence export, verify and run lineage, with one fresh server process a request, and
  writes JSON and a markdown table. `--tree` chooses the source tree, so two versions can be
  compared. For maintainers and operators; it is not part of the installed package. The results for
  v0.116.0 and the current code are in `docs/ops/dashboard-scale.md`.
