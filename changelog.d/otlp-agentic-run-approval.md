---
section: Added
---

- (experimental) OTLP ingest keeps the agentic run a span states (`agenticrun.uid`, `.name`,
  `.namespace` and `.phase`) in the call's `extensions["io.novafabric.agentic_run"]` and in
  `metadata.otlp.agentic_run_uids` (at most 32), and records the first
  `agenticrun.approval.completed` span event that says `Approved` or `Denied`, of a span with no
  `gen_ai.*` attribute in `human_approvals.jsonl`, marked as stated by the sender (`stated_by:
  otlp-sender`). Before, both were dropped. Tested with simulated spans only. An approval NovaFabric
  did not observe is no evidence of human oversight: the Annex IV export, the CAT audit trail and
  `nova evidence completeness` (`stated_counts`, `stated`) show it apart and count it in nothing.
