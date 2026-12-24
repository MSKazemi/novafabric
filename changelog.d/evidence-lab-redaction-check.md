---
section: Added
---

- **The EvidenceLab walkthrough now checks redaction.** It captures the agent once more with a
  made-up API key in each input (prompt, tool results, model reply, command argument, environment
  variable, the SDK's API key) and fails if any capsule, replay, diff or Evidence Bundle file holds
  one. CI runs it from the built wheel. The text of an asset file given to `nova register` is
  stored as written and is not part of this check
  ([EvidenceLab](examples/evidence_lab/README.md#no-planted-secret-is-stored)).
