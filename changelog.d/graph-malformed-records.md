---
section: Fixed
---

- **One malformed event record no longer stops knowledge-graph ingest or `nova graph agent`.** A
  line with an over-long integer or very deep nesting, or a `model_call_id` that is a list or an
  object, raised out of the whole ingest; a lone UTF-16 surrogate in an id or name did the same to
  the agent graph. A line that cannot be decoded is now skipped, and a surrogate is shown escaped
  (`\ud800`).
