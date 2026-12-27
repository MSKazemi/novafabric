---
section: Fixed
---

- **The knowledge graph's agent query shows models and tools again.** It no longer expects a
  verified-call count that the server does not send, and its column is gone. KG Agent Query names the
  models and tools instead of printing `[object Object]`, says when the server cut the answer, and says
  when there is no knowledge graph yet.
- **A cut lineage query answer is not counted as the whole one.** Provenance, blast radius, replay chain
  and time travel now say "at least", with the limit that cut the answer.
- **The Audit tab no longer reads a partly loaded log as empty.** An empty page with older entries left,
  and a search or result filter that matches none of the loaded entries, show a "Partial" notice.
