---
section: Fixed
---
- **A dashboard action is no longer answered with a 500 after it ran, only because its audit record could not be written.** Signing, ratchet, migration, import, indexing, knowledge graph, compliance export and metadata rebuild calls now check the dashboard audit log before they act, and answer 503 without doing anything when it cannot be written. When the write fails afterwards, the answer is the action's own with `audit_recorded: false`, so the call is not repeated by mistake.
