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
- **Writes, the run-history CSV and sign-in no longer fail on a damaged stored record** (works today). On `nova serve`,
  promoting, rolling back, unregistering or evaluating an asset whose stored status or spec cannot be read, and
  `POST /api/compliance/pii/erase` for a key whose creation time cannot be read, answered 500; they now answer 422 and
  change nothing. `GET /api/reports/run-history?format=csv` is refused before it starts, where it broke off after a 200.
  One byte that is not UTF-8, or a lone surrogate, in the issued-token file refused every issued token, and such a byte or
  a line nested too deeply in a hold ledger blocked releases in every registry; now only the damaged line or ledger is
  affected. `POST /api/admin/tokens` refuses a label with a lone surrogate, which made the list of tokens a 500. On `nova server`, `PUT
  /v0/assets/{asset_id}/promote` answers 422, `PATCH /v0/webhooks/{hook_id}` no longer stores a change that it then
  refuses, and an API key whose stored digest is damaged gets 401, not a 503 that says to retry.
- **Commands print one line for a damaged stored record, not a traceback** (works today). `nova promote direct`,
  `nova unregister`, `nova rollback` and `nova eval agent` ended in a Python traceback when the stored status (for
  `eval agent`: the spec) of the asset could not be read. They now print an `error:` line that names the asset, change
  nothing and exit 1, as before. `nova hold release` names the hold ledger that cannot be read, now on stderr.
- **An API key row or an asset status that is not UTF-8 text is a damaged record, not an outage** (works today). A request
  with such a key got a 503 that said to retry shortly; it now gets 401, and the other keys work as before. Only a damaged
  `last_used_at` refuses nothing. Listing and rotating answer 422, and revoking the key works. Promoting, rolling back or
  unregistering an asset with such a status answered 500, or ended in a traceback in the CLI; it is now refused with the
  same text as any other damaged status, and nothing is changed.
- **An asset whose stored spec cannot be read is no longer promoted** (works today), not with `--force` either: nobody can
  say what such a promotion approves. It can still be archived, and `nova unregister` still removes it, now also when
  the spec is not UTF-8 text. Commands that read an asset with such text print one line; the traceback before repeated
  the stored text. `nova diff` and `nova asset diff` exit 2 for it, because 1 means that the specs differ.
- **An asset row that is not UTF-8 text no longer breaks what does not need it** (works today). One damaged version made
  every rollback of the asset fail, and `latest` too. A rollback to a healthy version now works, also when the version it
  withdraws is the damaged one. It is refused when the version text of a registration is damaged, or is not what the
  status history gives for it, because that may be the version in production, and when the status or spec of the version
  to restore cannot be read, also if that version was in production before. It is also refused when a version that
  entered production after the one it would withdraw has an unknown status. For a damaged version text, which no command
  can repair, the refusal says how to get out. An asset whose type is not UTF-8 text is
  not archived, because the policy can judge by type, and a promotion is refused when the spec changes after its gates
  ran. Reading the damaged asset itself, or a list with it, was a 500 on
  `/api/assets`, `/api/assets/{asset_id}`, `/api/assets/{name}/{version}`, `/v0/assets` and `/v0/assets/{asset_id}`, and is
  now a 422 that both API contracts list.
- **A legal-hold reason with a lone surrogate is refused** (works today). `POST /api/holds` answered 500 but stored the
  hold, and from then on `GET /api/holds` was a 500 for everybody. A reason that is stored already is listed with the
  character escaped. A run whose stored path holds a NUL no longer cuts off the run-history CSV, and a token record
  with a field of the wrong type no longer breaks the list of tokens.
