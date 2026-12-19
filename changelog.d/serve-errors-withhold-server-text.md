---
section: Fixed
---

- **`nova serve` error answers no longer carry raw exception text.** A missing optional module (501),
  an unusable evidence signer trust list (500) and an evidence bundle that cannot be read (422) answer
  with the same status, a short message and an error reference; the detail is in the server log.
