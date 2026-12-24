---
section: Fixed
---

- **The Evidence Bundle README recipe now says to check every signer, and how to escape
  non-ASCII text.** In releases v0.57.0 to v0.121.0 the recipe never says to compare the signer
  keys with one you obtained elsewhere, so a bundle with some statements re-signed by another key
  passes every step. A script that pins only the run statement's certificate reports it as trusted.
  `nova verify <bundle>.zip --public-key` (v0.106.0 and later) rejects it. The text ships inside
  new bundles; bundles already exported keep the old one.
