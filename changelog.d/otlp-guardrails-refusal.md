---
section: Fixed
---

- **A request that NeMo Guardrails refused no longer imports over OTLP as a success**
  (experimental). A rail span that blocked (`rail.stop`) was only counted, so the capsule showed
  a successful model call and nothing about the refusal. The rail's name, type and outcome are now
  recorded in `guardrail_events.jsonl`, and the run is `partial` with `guardrail_blocked` (or
  `guardrail_outcome_unknown` for a rail that failed or does not say how it ended) in
  `metadata.otlp.status_reasons`. A rail's decisions, reason and input, and span event content, are
  not imported. Capsules already imported are unchanged; re-import the export to record a refusal.
