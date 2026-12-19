---
section: Security
---

- **`nova serve` sends `Strict-Transport-Security` over TLS.** For a host name that is not
  loopback, responses now carry `max-age=31536000`, so a browser uses only HTTPS for that name,
  on every port, for a year. Plain HTTP and loopback names get no such header.
