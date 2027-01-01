---
section: Changed
---

- **A run whose recorded command held a password or cookie for `curl`, `mysql` or `sshpass` cannot be
  replayed from its capsule.** The value is masked, so `nova replay` in mocked mode refuses such a new
  capsule (exit 1, `argv_redacted`); v0.129.0 replayed it. Pass the value in a file the tool reads, or
  in an environment variable that you also set for the replay. Capsules captured before are not changed.
