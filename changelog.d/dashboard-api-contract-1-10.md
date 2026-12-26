---
section: Changed
---

- **The dashboard API contract is 1.10** (v0.124.0 speaks 1.9). It adds the names of the four file
  checks that `nova serve --console-read` mounts since v0.124.0: `console_read_assure_baseline_verify`,
  `console_read_eval_suite_chain_verify`, `console_read_safety_case_verify` and
  `console_read_evidence_runai_verify` (experimental). A dashboard of this contract does not report
  a server on 1.9 as lacking them ([contract version](docs/api-reference.md#dashboard-api-contract-version)).
