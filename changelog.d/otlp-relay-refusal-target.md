---
section: Changed
---

- **An imported NeMo Relay refusal now says which tool was refused** (experimental). The guardrail
  record was named after the guardrail only; its `details.target_name` now holds the checked
  target's name. The user guide lists what Relay and NeMo Guardrails imports still do not show.
  Capsules already imported are unchanged.
