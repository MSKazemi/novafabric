---
section: Added
---

- **An OTLP trace request that is sent again no longer makes a second capsule** (experimental).
  `POST /api/otlp/v1/traces` answers with the capsules the request already made, and
  `received_again`. The request is recognised by a keyed digest of its decoded body, bound to the
  sender's token. The index is `$NOVAFABRIC_HOME/otlp-requests/`, limited to the newest 100,000
  requests. A sealed capsule is never changed, and one deleted since is not written again.
