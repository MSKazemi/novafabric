---
section: Fixed
---

- **SCITT signing and verification (experimental) report their failures as `ScittError`.** An
  encrypted or otherwise unreadable bundle archive, and an issuer or subject that is not valid
  UTF-8, raised other exception types. An empty `subject` was replaced by the default instead of
  being refused, and an oversized issuer produced a statement that verification rejects.
