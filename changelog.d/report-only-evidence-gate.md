---
section: Added
---

- **`nova eval evidence-gate` reports whether an experiment comparison has the evidence to count**
  (experimental). It answers `PASS_CANDIDATE`, `FAIL` or `UNKNOWN`, blocks nothing and exits 0 for
  every verdict. An altered capsule or a significant regression is a `FAIL`; a missing or
  unverifiable capsule, seal or score, one score used for two results, or too few items, is `UNKNOWN`
  ([CLI reference](docs/cli-reference.md#nova-eval-evidence-gate-experimental)).
