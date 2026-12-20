---
section: Security
---

- **Evidence Bundle verification compares more of each member header.** `nova verify`,
  `nova serve` and the browser verifier now also refuse a bundle whose member header states a
  different ZIP version or modification time than the ZIP index does.
