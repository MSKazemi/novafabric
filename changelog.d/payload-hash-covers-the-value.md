---
section: Fixed
---

- **The event envelope specification says what `payload_hash` covers.** It is the payload's value,
  written with sorted keys and no whitespace, not the bytes on the wire as the Go comment said; hashing
  the received bytes never matched the reference corpus. The specification also said that the collector
  attaches the hash, but no component computes or checks it today. No hash and no format changes.
