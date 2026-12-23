---
section: Fixed
---

- **A guardrail that stopped a run no longer imports over OTLP as a success when it is reported as
  an OpenInference `GUARDRAIL` span** (experimental). Such spans were only counted. One that
  blocked, failed or reports no readable verdict is now recorded in `guardrail_events.jsonl` (span
  name and outcome), and the run is `partial` with `guardrail_blocked` or
  `guardrail_outcome_unknown`. A pass is read from NeMo Agent Toolkit and NeMo Relay exports.
  **Behaviour change:** other producers report no verdict in the span, so their guardrail runs now
  read `partial` with `guardrail_outcome_unknown` even when the check passed. Their records say
  `error` with `details.reason` `no_verdict_reported`, never `blocked`. Capsules already imported
  are unchanged.
