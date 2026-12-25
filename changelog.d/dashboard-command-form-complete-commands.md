---
section: Fixed
---

- **The command forms of the dashboard write what you set.** Clearing an option that is on by default now
  writes its off flag (`nova capture --no-daemon`, `nova aibom generate --no-include-datasets`, and
  `--no-validate` for the two `nova kg` build commands); before, the option stayed on. While a required
  value is empty, the preview marks its place, **Copy** is off and the form says which value is missing.
  A required choice no longer shows its first value while the command omits it.
