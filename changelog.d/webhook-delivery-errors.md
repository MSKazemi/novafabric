---
section: Security
---
- A failed webhook delivery records a short, bounded error: the status code or
  error type and the endpoint's scheme and host. It no longer carries the URL's
  credentials, path or query, or text chosen by the receiver. A refused webhook
  URL is named the same way.
