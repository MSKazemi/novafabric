---
section: Security
---

- **A binary file that holds a PEM private key on several lines is dropped from the capsule**
  (works today; rule `private-key`, pack 0.12.5), as a binary with any other detected secret is.
  Before, its lines were read one at a time and the key stayed, for example in an uncompressed
  archive or a database file under `outputs/`. The `BEGIN` line must be followed by real key text, so
  a crypto library or a tool that only names it is kept. Capsules already written are unchanged:
  check those with binary outputs before you share them, and replace a key you find.
- **A PEM private key in JSON text that writes `/` as `\/` is masked wherever the first `/` is**
  (works today; pack 0.12.5). With one in the first 16 characters of the key, as in some EC and
  encrypted keys, the key stayed in clear.
