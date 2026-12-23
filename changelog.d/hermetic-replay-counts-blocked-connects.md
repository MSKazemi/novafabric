---
section: Added
---

- **`nova replay --hermetic` counts blocked network connection attempts under bubblewrap when `strace` is installed.** The count covers every process of the replay and is reported as `connections_blocked` with `counting: strace`; without strace, or under the Landlock backend, the count stays null, never 0.
