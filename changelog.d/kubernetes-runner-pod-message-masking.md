---
section: Fixed
---
- **A pod message quoted by the Kubernetes runner is masked like the other client output.** The
  `runner_error` of a run that could not start, or that timed out on an image pull, now has
  `extra_env` values and secret flag values of the command masked before the message is shortened.
