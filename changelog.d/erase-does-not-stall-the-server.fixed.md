---
section: Fixed
---

- **An erasure that waits for `dek.db` no longer holds up `nova serve`** (experimental). `POST /api/compliance/pii/erase` and
  `POST /api/compliance/erasure/request` ran on the event loop, so while another program used the file, no other request was
  answered for up to 30 seconds at a time. Erasures now run apart, one at a time. When the file stays in use,
  `POST /api/compliance/pii/erase` says that the key was kept and that the request can be sent again; before, the answer
  was a general error.
