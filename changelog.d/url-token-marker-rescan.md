---
section: Security
---

- Redaction: the marker left for a secret used as URL userinfo
  (`https://[REDACTED:<rule>]@host`) is no longer read as `user:password`. A second
  pass of the capture scanner no longer changes it or reports a `url-password` finding.
- Support bundles: a token alone in an `http(s)` URL is also redacted when a letter or
  `_` comes right before the scheme, as in escaped log text (`\nhttps://token@host`).
