---
section: Fixed
---

- **A malformed stored policy or signed proposal is refused instead of ending in a 500 or a traceback** (works
  today). `GET /api/seal/policy` (`nova serve`) and `GET /v0/seal/policy` (`nova server`) answer 422 with a fixed
  text and an error reference when the stored promotion policy is not a JSON object or cannot be read; `/api` used to
  answer 200 for a list. `nova seal approve` ends with exit code 1, stores nothing and says why when the signed
  proposal is not a JSON object or its envelope has no canonical JSON. It now prints the signed fields literally: a
  `[/bold]` in a justification ended the command, and other Rich markup changed what the approver saw.
