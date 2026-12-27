---
section: Security
---

- **The MCP evidence server no longer passes on free text that the author of a capsule or bundle put
  in a name.** File names, a bundle's signed `run_ids`, seal notes and verification error lines are
  returned only in the form of a name or id; anything else is marked as withheld. A file name may
  use letters and digits of any script and `. _ + -`; one with a space, an invisible character or
  other punctuation is withheld, so use `nova verify` or `nova diff` to read it. Run ids must be
  ASCII id-shaped. `nova verify` output is unchanged. Capsule and bundle names are still returned as
  recorded.
