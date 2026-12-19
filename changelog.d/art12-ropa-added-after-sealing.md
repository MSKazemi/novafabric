---
section: Security
---

- **The EU AI Act Art. 12 report and the GDPR RoPA entry no longer read files added to a capsule
  after it was sealed.** An Art. 12 row that such a file would have served now says it was not read,
  the evidence reference no longer digests it, and an added event stream or trace leaves
  `tamper_evidence` not established. Regenerate reports made from sealed capsules that may have
  gained files.
- **A regulatory report whose sealed view cannot be made now stops with the error** instead of
  reading the capsule in place, added files included.
