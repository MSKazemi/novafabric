---
section: Fixed
---

- **The reply to a Gemini interaction cancel request no longer adds token usage** (experimental).
  Cancelling an interaction that had already finished could count its tokens twice. The Gemini API
  and Vertex AI cancel calls reply with the Interaction resource, and their reference does not say
  whether its `usage` repeats what was already reported, so it is not counted. The record says so
  under `extensions["io.novafabric.usage_not_recorded"]`. A cancel path written with percent-encoded,
  doubled or trailing slashes, or an encoded colon, counts as a cancel too. The tokens of a
  background interaction that is cancelled before it ends are therefore not recorded.
  Existing capsules are unchanged.
