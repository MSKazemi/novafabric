---
section: Fixed
---

- **An imported trace no longer loses a call from its cost and token figures.** A model-call record
  that states token counts and nothing else of the reply could be read as a transport copy of
  another call to the same model that ran around it, and was then not counted. A record with a
  token count is now always a call of its own.
