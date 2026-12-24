---
section: Security
---

- **A signed field can no longer add a line to what `nova seal approve` shows** (works today). A line break in the
  justification, timestamp, environment or certificate name of a proposal, or padding that wrapped at the edge of the
  terminal, could show the approver a second `target_env:` line chosen by the proposer. Line breaks and other
  characters that do not print are now spelled as escapes, and a long field wraps under its own value.
  `nova seal verify` spells signed text the same way and wraps the signed environment and the failure reason so.
