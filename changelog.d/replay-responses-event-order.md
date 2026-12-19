---
section: Fixed
---

- **A replayed OpenAI Responses API stream now has the delivered event sequence
  (experimental).** Capture records the event types in order, without content, and
  mocked replay serves the rebuilt events in that order. Reasoning, hosted-tool and
  refusal events are not served. Capsules recorded earlier replay as before.
