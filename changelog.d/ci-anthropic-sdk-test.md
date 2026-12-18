---
section: Added
---

- **The Anthropic SDK stream-replay case now runs in CI, not just locally.** `anthropic`
  (Apache-2.0) is a development-only dependency (ADR-0024 Tier A); it is never required at
  runtime. The case errors, rather than skipping, when the SDK is missing.
