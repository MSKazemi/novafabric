---
section: Security
---

- **A `422` answer no longer repeats a private key sent by mistake in a form other than PEM** (`nova serve`,
  `nova server` and the collector). Nothing given at a field that takes a key is repeated, and elsewhere a JWK
  with `d`, or a DER or OpenSSH private key as base64 or hex, is left out. The bare 32 bytes of a key in another
  field look like a digest and are still repeated.
