---
section: Security
---

- **Sign-out and log redaction are stricter (experimental).** An unused live-stream ticket is now
  refused once the browser session that asked for it has ended, and log redaction also covers
  parameter names that are percent-encoded and parameters encoded inside another value.
