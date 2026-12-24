---
section: Fixed
---

- **A compliance export (`POST /api/compliance/export/{kind}`) no longer repeats the text of a type,
  key or pydantic error** (works today). Such an error, for example from a request field with the wrong
  structure, went into the 400 answer and the server's audit log, sometimes with parts of the payload.
  The answer is now one fixed sentence with a reference to the server log, and the audit log names only
  the error type. A refusal the export itself words is unchanged.
