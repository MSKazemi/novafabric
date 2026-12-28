---
section: Fixed
---

- **The runners no longer crash on a command argument, path or directory name that is not UTF-8.**
  LSF and PBS job scripts carry the original bytes, and the LSF job report is masked against them.
  NovaFabric's own messages, and the job script copy a PBS run keeps in the capsule, show such a
  byte as an escape (`\udcff`).
