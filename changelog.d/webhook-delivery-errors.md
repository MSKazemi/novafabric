---
section: Security
---
- A failed webhook delivery records a short, bounded error: the status code or
  error type and the endpoint's scheme and host. It no longer carries the URL's
  credentials, path or query, or text chosen by the receiver. Errors stored
  earlier are cleaned when they are read. A refused webhook URL, and the URL in
  the create and update audit entries, are named by scheme and host.
- A webhook URL with an invalid host or port is refused, and a delivery that
  cannot be attempted is recorded as failed. The HTTP client no longer logs the
  URL of a webhook delivery.
- Webhook API answers show a URL password as `***`.
