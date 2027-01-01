---
section: Security
---
- Revoking an issued dashboard token now also revokes the topology-viewer tokens it asked for.
  Before, they stayed accepted until their own time limit (15 minutes). Viewer tokens that were
  issued before this version are not linked to a token and end at that limit.
