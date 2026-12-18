---
section: Fixed
---

- **The incident triage panel now says what its export command changes.** It described
  `nova incident export <id> --format aim` as changing no record. The command moves an open incident
  to `reported`, which cannot be undone. The command itself behaves as before.
