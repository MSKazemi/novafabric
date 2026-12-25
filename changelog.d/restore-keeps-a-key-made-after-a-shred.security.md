---
section: Security
---

- **`nova restore` no longer destroys the key of a subject captured again after a crypto-shred** (experimental).
  The replay destroyed any key of a shredded subject, so what was captured later could not be read after a restore,
  which reported success. It now destroys only the shredded key: the one with the fingerprint in the erasure receipt,
  or one made before the time in it. When the key was made between that time and the later one in the log, or a time is
  missing, it keeps the key, fails and says what to check.
- **The docs no longer tell you to rotate `NOVA_PII_PEPPER`.** After a change, the `crypto-shred` action of
  `nova retention apply` does not see earlier captures of a subject and may destroy a key they still need. If you have
  changed it, remove the `crypto-shred` bindings while you keep capsules from before the change.
