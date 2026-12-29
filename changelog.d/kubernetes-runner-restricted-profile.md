---
section: Added
---

- **`--runner kubernetes` accepts `--runner-option security_profile=restricted`** (experimental):
  non-root, all capabilities dropped, default seccomp profile. Unset, the Job manifest is unchanged.
