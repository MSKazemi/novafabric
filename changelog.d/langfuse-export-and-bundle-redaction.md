---
section: Fixed
---

- **Support bundles mask more provider keys.** A Langfuse secret key or an OpenAI project, service
  or admin key standing alone in a log line or value is now masked, and so is the whole of a long
  Anthropic key (redaction ruleset `v14`). Check bundles made earlier before sharing them.
- **The experimental OTLP export reports two cases correctly.** A header value with leading or
  trailing whitespace is refused before sending, instead of being reported as possibly delivered,
  and a reply body sent very slowly is given up as `unconfirmed` instead of outlasting `timeout_s`.
