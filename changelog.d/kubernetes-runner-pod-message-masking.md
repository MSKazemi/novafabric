---
section: Fixed
---
- **Pod messages and `kubectl` errors quoted by the Kubernetes runner are masked like the other
  client output.** The `runner_error` of a run that could not start, or that timed out on an image
  pull, and `kubectl`'s own error text (in `runner_error`, the run's stderr, the runner metadata and
  the log) now have `extra_env` values and secret flag values of the command masked before the text
  is shortened.
