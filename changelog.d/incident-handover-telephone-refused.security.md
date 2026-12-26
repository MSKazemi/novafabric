---
section: Security
---

- **`nova incident handover` also refuses a text that holds a telephone number** (experimental). It
  names the field and never the value, and writes nothing. A number is recognised only in its written
  forms (with `+`, grouped 3-3-4, an Italian mobile, or with a leading `0` or `00` and separators); a
  bare run of digits passes, and so does 3-3-4 written with spaces alone.
