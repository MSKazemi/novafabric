---
section: Security
---

- **A captured log or text file with a few bytes that are not text is masked by name too.** One byte that
  is not UTF-8, or a NUL, made the file count as binary, so a value that only its name marks as a secret
  (such as a password after `DB_PASSWORD=`) was stored as written. The captured stdout and stderr, and files
  named as text (`.log`, `.env`, `.json`, `.yaml` and a few more), are now masked in place when they show no
  sign of a binary: no binary signature, no two NUL bytes in a row, and no control byte that text does not
  hold. Only the value changes. A file with a known key in it is still dropped, and any other file that is not
  clean text stays byte for byte, so such a value can remain in it. After upgrading, rotate what such output
  held. `nova redact <capsule_dir>` applies the same rules to an existing capsule; it rewrites files in place,
  so keep a copy first. A sealed capsule needs `--force-unseal`, which removes its seal.
- **The value under a quoted `api_key` or `apiKey` is masked** (rule `api-key-field`, rule pack 0.15.8,
  40 rules), as in `{"api_key": "…"}`. A reference such as `${NAME}` is kept. When anything is masked
  in the recorded or replayed output, a replay of an older capsule can read `not_compared`.
