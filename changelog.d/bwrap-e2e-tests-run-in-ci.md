---
section: Changed
---

- **CI now runs the remaining bubblewrap end-to-end tests** (server replay sandbox, project
  maskers, native transports and planted-link handling under `--hermetic`), which skipped on every runner that denies
  unprivileged `bwrap`. They run as root in the `integration` job, and a skip fails it.
