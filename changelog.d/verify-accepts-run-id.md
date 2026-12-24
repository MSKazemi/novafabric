---
section: Fixed
---

- **`nova verify` accepts the run id that `nova capture` prints** (experimental, like the
  command), as `nova validate` and `nova replay` do. A path that exists always wins, and a note on
  stderr names the copy that is verified. When nothing is found, the message says where it looked.
