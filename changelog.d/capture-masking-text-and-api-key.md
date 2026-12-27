---
section: Security
---

- **A captured output or file with a few bytes that are not text is masked by name too.** One byte that
  is not UTF-8, or a NUL, made the file count as binary, so a value that only its name marks as a secret
  (such as a password after `DB_PASSWORD=`) was stored as written. When such a file is nearly all text
  (at most 8 bytes plus 1 in 25 that are not) and holds no known key, it is now masked in place. A file
  with a key in it is still dropped. A file with more such bytes, such as most Latin-1 text in French or
  German, is handled as before. Upgrade, then run `nova redact <capsule_dir>` on capsules whose output
  was not UTF-8 text, and rotate what they held. A sealed capsule needs `--force-unseal`, which removes
  its seal.
- **The value under a quoted `api_key` or `apiKey` is masked** (rule `api-key-field`, rule pack 0.15.8,
  40 rules), as in `{"api_key": "…"}`. A reference such as `${NAME}` is kept. When anything is masked
  in the recorded or replayed output, a replay of an older capsule can read `not_compared`.
