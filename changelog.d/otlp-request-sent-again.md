---
section: Added
---

- **An OTLP trace request that is sent again no longer makes a second capsule** (experimental). An
  exporter whose request timed out sends it again, and every total over both capsules counted the run
  twice. `POST /api/otlp/v1/traces` now answers with the capsules the request already made, and
  `received_again`. The request is recognised by a keyed digest of its decoded body, bound to the
  sender's token and to the settings that change the result; it is stored as
  `metadata.otlp.request_digest`. An unsealed capsule counts the copies in
  `metadata.otlp.request_received_again`; a sealed one is never changed. A retry after a failed
  attempt writes what is missing. A capsule that was deleted since is not written again. The index is
  `$NOVAFABRIC_HOME/otlp-requests/`, limited to the newest 100,000 requests.
