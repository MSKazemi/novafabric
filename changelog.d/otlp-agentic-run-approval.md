---
section: Added
---
- (experimental) OTLP ingest keeps the agentic run a span states (`agenticrun.*`) in the call's
  `extensions["io.novafabric.agentic_run"]` and in `metadata.otlp.agentic_run_uids`, and records an
  `agenticrun.approval.completed` span event in `human_approvals.jsonl`, marked as stated by the
  sender. Before, both were dropped. Tested with simulated spans only.
