---
section: Security
---

- **The secret scan reads UTF-16 text that has no byte-order mark.** A log or text document written that way was
  read as a binary, so its values were not masked. It is now masked in its own encoding, like UTF-16 with a mark.
  Files over 64 MiB and capsules already written are not covered.
