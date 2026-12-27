---
section: Security
---

- **A captured output or file with a byte that is not UTF-8, or a NUL, is masked as text.** Before, it
  was treated as binary, so a value that only its name marks as a secret (such as a password after
  `DB_PASSWORD=`) was stored as written. All other bytes are kept. Real binaries are handled as before.
  Upgrade, then run `nova redact <capsule_dir>` on capsules whose output was not UTF-8 text, and rotate
  what they held. A sealed capsule needs `--force-unseal`, which removes its seal.
- **The value under a quoted `api_key` or `apiKey` is masked** (rule `api-key-field`, rule pack 0.15.8,
  40 rules), as in `{"api_key": "…"}`. A reference such as `${NAME}` is kept. When anything is masked
  in the recorded or replayed output, a replay of an older capsule can read `not_compared`.
