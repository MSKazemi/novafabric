---
section: Security
---

- **A restore is stricter about which shred a repeated record belongs to.** A record that names
  another capsule's receipt counts with a shred only when both log the same receipt path, or the
  receipt is named after the shred. The restore also fails, and keeps the key, when a sweep that
  shredded the subject logged that no key was left after the kept key was made. The guide says what
  an audit log that lacks records still leaves open
  ([guide](docs/ops/backup-restore.md#a-shred-whose-receipt-is-not-found)).
