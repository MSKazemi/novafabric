---
section: Security
---

- **Ledger anchoring no longer follows a link.** If `.ledger/`, or a file `nova ledger anchor` or
  `nova evidence attest-replay --anchor` would write in it, is a symbolic link or not the expected
  kind of file, the command refuses before writing anything and exits non-zero. Before, a linked
  `.ledger/` let the chain files and checkpoint be written outside the capsule.
