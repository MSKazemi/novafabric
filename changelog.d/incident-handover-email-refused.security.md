---
section: Security
---

- **`nova incident handover` refuses a text that holds an e-mail address** (experimental). It checks
  the same fields it scans for secrets, names the field and never the value, and writes nothing.
  Names of people and telephone numbers are not recognised. Remove the address and run it again.
