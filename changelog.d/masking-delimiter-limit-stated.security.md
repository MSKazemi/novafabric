---
section: Security
---

- **The masking limit for a quoted value that starts with `;` or `,` is stated in full.** The CLI
  reference and the support bundle's `MANIFEST.txt` now say that a value such as `password="; hunter"`
  stays readable in a line of text, because it holds no digit, and list where such a value is replaced
  anyway. The masking rules are unchanged.
