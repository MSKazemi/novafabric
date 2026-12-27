---
section: Fixed
---

- **A tool-call-only run's missing similarity score is no longer shown as a failure.** The console
  reports a completed semantic replay with nothing to compare as information, not as an error. The
  `replay_support` tool of the evidence MCP server now notes `no_score_no_response_text` when no
  recorded response has text.
