---
section: Fixed
---

- **A damaged stored record is a 422 with a reason, not a bare 500** (works today). When a row held text that was not
  JSON, JSON of the wrong type or a word where a time belongs, these `GET` routes answered 500: on `nova serve`
  `/api/runs`, `/api/runs/search`, `/api/reports/run-history`, `/api/analytics/summary`, `/api/assets/{name}/diff`,
  `/api/compliance/erasure/status`, `/api/kg/entity-queue` and `/api/seal/policy`; on `nova server` `/v0/capsules`,
  `/v0/api-keys`, `/v0/webhooks` and its sub-routes, `/v0/replays/{replay_id}` and its events, `/v0/seal/policy` and
  `/scim/v2/Users`. They now answer a fixed text with an error reference, and the server log names the record in most
  cases. Both API contracts list the 422. `GET /api/lineage/edges`, and the fields that already fell back to an empty
  value when they were not JSON, now do so for any JSON of the wrong type or nested too deeply.
- **One damaged API key, user or webhook no longer blocks the others on `nova server`** (works today). When one key row
  held roles that were not JSON, `DELETE /v0/api-keys/{key_id}` and the rotate route failed for every key; revoking now
  works for all of them, the damaged one included. A SCIM user whose stored e-mails cannot be read can be deactivated
  and deleted, and a group change with that user as a member reaches the other members. A webhook with a damaged event
  filter no longer stops delivery to the others: only that webhook is skipped, and the audit log says so.
