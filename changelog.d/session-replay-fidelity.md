---
section: Added
---

- **`nova session replay` reports each turn's fidelity and can require a faithful one**
  (experimental). A `mocked` turn is `reproduced` when its command exits 0, without comparing
  its output; each such turn now also carries the `fidelity` verdict of `nova replay`, in the
  result record (a new optional field) and, when it is not `faithful`, in the text output.
  `--require-faithful` exits 4 unless every selected turn was replayed and is `faithful`, and 0
  when it is, as on `nova replay`. Turn statuses, the session verdict and default exit codes are
  unchanged.
