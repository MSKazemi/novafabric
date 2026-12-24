---
section: Added
---

- **Each signing-key ratchet rotation leaves an audit entry** (experimental). `nova seal ratchet
  rotate`, the dashboard and `nova backup restore` append one `seal.ratchet.rotate` entry before the
  old key is erased. It holds no key material. If the audit log cannot take the entry, nothing is
  rotated: `nova seal ratchet rotate` exits 1.
