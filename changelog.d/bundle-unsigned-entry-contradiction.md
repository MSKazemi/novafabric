---
section: Fixed
---

- **`nova verify` fails an Evidence Bundle whose one unsigned manifest entry contradicts the signed
  ones** (works today). The members statement cannot sign its own `signatures[]` entry, so its
  `signer_identity`, `issuer` and `signature_algorithm` are now compared with the signed entries of
  the same key, and a second such entry is refused. The API, the MCP evidence server and the browser
  verifier do the same. Its `signed_at` stays unsigned and is never shown. A manifest path that is a
  list or an object is now a failed check, not a crash.
