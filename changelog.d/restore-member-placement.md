---
section: Security
---

- **`nova restore` refuses a set member that would land somewhere else than it says.** A member's path
  must now have the form `nova backup` writes for its origin. Restore only sets from a source you
  trust, and pin the signer with `--signer-key`.
