---
section: Added
---

- **`nova eval evidence-gate` reports whether an experiment comparison has the evidence to count**
  (experimental). It answers `PASS_CANDIDATE`, `FAIL` or `UNKNOWN`, blocks nothing and exits 0 for
  every verdict. An altered capsule or a significant regression is a `FAIL`; a missing or
  unverifiable capsule, seal or score, one score, capsule or run used for two results, more than one
  effective score for the metric on an item, a score the item leaves out or that belongs to another run,
  a run that did not succeed, or too few items, is `UNKNOWN`
  ([CLI reference](docs/cli-reference.md#nova-eval-evidence-gate-experimental)).
