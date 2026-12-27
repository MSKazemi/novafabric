---
section: Security
---

- **The capsule secret rules mask more forms of a secret** (rule pack 0.15.6, 38 rules). The value under a quoted
  key such as `accessToken` or `client_secret`, a `Bearer` token with an apostrophe inside it (when 8 characters or
  more and a digit follow the apostrophe), and a secret flag right after a written `\n` in a shell command line. In the manifest, a list, an object or a `{name, value}`
  pair under a secret's name is masked too, and the redaction proof keeps no plain digest of a value that only
  the item before it names. The capsule format is unchanged and capsules written earlier are not changed. A replay
  of an older capsule that has masked output can read `not_compared`: capture the recorded run again. The
  forms still not detected are listed in [the Run Capsule page](docs/architecture/run-capsule.md).
- **Support bundles and audit records mask a `Bearer` credential with two to four apostrophes in a row**
  (redaction ruleset v29).
