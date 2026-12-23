---
section: Fixed
---

- **The dashboard no longer shows some failed reads as empty results.** The Registry tab reported
  "No unregistered assets detected" when the suggestion read failed; it now shows the error. The
  knowledge-graph agent query, alias list and entity review queue no longer report "none" after a
  failed read. The fix is in the dashboard source; the committed bundle is rebuilt separately.
