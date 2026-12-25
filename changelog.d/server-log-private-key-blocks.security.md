---
section: Security
---

- **A private key in the text of a logged `nova serve` error is masked as one block** (works today). The log was masked line by line, so the lines of a key body in an error message stayed readable there. Answers to clients never held this text. Log lines already written do not change.
