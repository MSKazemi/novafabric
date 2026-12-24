---
section: Fixed
---

- **`nova collector rebuild` checks its stream, subject and paths before it contacts the broker** (works today). A name
  NATS does not accept, an empty option, and a `--target` or `--report` that cannot be written exit 2. A subject the
  broker refuses is one line and exit 1. When no event matches the subject, a warning says so.
