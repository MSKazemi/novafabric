---
section: Security
---

- **A signed field can no longer add a line to what `nova seal approve` shows** (works today). A line break in the
  justification, timestamp, environment or certificate name of a proposal, or padding that wrapped at the edge of the
  terminal, could show the approver a second `target_env:` line chosen by the proposer. Line breaks and other
  characters that show nothing or look like a blank are now spelled as escapes, and a long field wraps under its own
  value. `nova seal verify` does the same for the signed environment, the failure reason and, for each replaced
  approval, the signer and the time, which are now on lines of their own. The wrapping does not depend on how wide a
  terminal draws a character, and both commands print warnings of the log the same way, after `Warning:`.
