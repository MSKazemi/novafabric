---
section: Fixed
---

- **`nova capture` says where a failed command's output is** (works today). The output goes into
  the capsule and not to the terminal, so a failed run used to show no reason. It now prints
  the exit status and the path of `outputs/stderr.txt` (or `stdout.txt`), never the content.
  The `Capsule written` line is no longer wrapped, so its path can be copied.
