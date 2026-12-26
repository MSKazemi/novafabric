---
section: Added
---

- **`nova incident handover --approval FILE` names a signed approval** (experimental). The file is
  the one `nova seal approve` stores; its signature is verified before the handover is written, and
  `nova verify-envelope --approval FILE` verifies it again for the recipient. The approver is
  recorded by key fingerprint, not by name. Without `NOVAFABRIC_PROMOTE_CA_BUNDLE` the handover
  says `unanchored`.
- **An `approval` or `decision` link in a handover is now shown as signed by no approver**
  (experimental). `nova incident handover` warns, and `nova verify-envelope` says so beside each.
