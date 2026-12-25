---
section: Security
---

- **The `crypto-shred` of `nova retention apply` honours the WORM locks and legal holds of every registry**
  (experimental). It read only the locks of the registry it was run for, so a capsule locked in another one could lose
  its key. `plan`, `status` and `explain` show such a lock too, and another registry's unreadable `worm.db` skips the
  shred. A lock on a due capsule whose `redaction_manifest.json` is unusable also keeps the key, and a key whose shred
  failed once is kept for the rest of the run.
- **A key destroyed by a `crypto-shred` goes on record also when the run is cut off** (experimental). The proof is
  kept in `dek.db`, in the transaction that deletes the key, and the next `nova retention apply` writes the receipt and
  the audit entry from it, so that a restore can repeat the shred. Until that run nothing is on record, and a lost
  `dek.db` loses the proof. A receipt that cannot be written (`receipt_not_written`) or a damaged proof
  gives exit code 1.
- **Erasure receipts of `nova retention apply` and the erasure queue are written with mode 0600.** They name the subject.
- **A `crypto-shred` skips a capsule that names more than one subject** (`several_pii_subjects`), whose other subjects a
  restore could not shred again, and, without `NOVA_PII_PEPPER`, one that names its subject by id while it or
  another capsule names one by HMAC (`pii_pepper_unavailable`; `plan` and `apply` name the variable on stderr).
- **The erasure receipts of two subjects under one capsule name are both kept** (experimental). The second replaced the
  first, and a restore of an older backup then brought the first subject's key back without a word.
- **`nova retention plan` no longer shows a `crypto-shred` as due when a capsule that stays needs the key.**
