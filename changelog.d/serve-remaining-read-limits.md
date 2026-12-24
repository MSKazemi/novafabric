---
section: Fixed
---

- **The last known `nova serve` routes that loaded a capsule file of any size now hold it to the read
  limits** (works today). On a shared server, asset suggestions, the HIPAA proof, the BagIt and PCCP
  examiner exports, evidence binding and redaction answer 413 for a file over the existing
  `--max-diff-*` limits, naming the file and the limit. The ISO 42001 export names such a run in
  `omitted_capsules`, a topology seed names it in `errors`, and a dry-run replay says when its report
  text is left out. A local server still has no limit unless you set one.
- **Approvals and tool-permission events are bounded and say so** (works today).
  `GET /api/assets/{asset_id}/approvals` returns the 500 newest, and
  `GET /api/runs/{run_id}/tool-permission-events` at most 10,000, each with a total and a truncated
  flag. `GET /api/storage/manifest-chain` counts the entries it could not read in
  `unreadable_entries`; before, it left them out silently.
