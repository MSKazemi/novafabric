---
section: Security
---

- **`POST /api/runs/{run_id}/redact` refuses a field it does not know, and no longer holds up the server.**
  An unknown field in the body, such as `dry_run`, is now refused with 422 and nothing is redacted; before, it was
  ignored and the run was redacted in place. The scan now runs off the event loop, and a second request for a run
  whose redaction is still running answers 409.
