---
section: Fixed
---

- **The Claude Code plugin's audit and debug skills (0.3.2) now forbid `nova validate --write`.**
  With `--schemas` that option stores verdicts in the `tool-calls.jsonl` of an unsealed
  capsule, so it changes evidence. Run `claude plugin update novafabric@novafabric` to get
  the new skills.
