---
section: Fixed
---

- **Two tutorials now say what `inputs/` and `outputs/` hold.** "Prove a run to an auditor" and the
  feature tour said the capsule kept the run's input data, stdin and the files the command wrote. It
  keeps stdout and stderr: `inputs/` is created empty, and the command's own files are not copied.
