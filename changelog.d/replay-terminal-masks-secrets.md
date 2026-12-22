---
section: Security
---

- **`nova replay` no longer prints a secret-shaped value from the run that `replay_result.yaml` masks.** The file
  already masked names and error text; the terminal printed the same fields as they came out of the run
  (environment warnings, divergence and error text, live tool names, fidelity check names, a removed output capsule,
  a substitution note). It now shows the masked text. What a replay records by default, and the dry-run report file,
  are not changed.
