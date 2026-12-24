---
section: Changed
---

- **`nova rollback` no longer restores by itself a version an operator archived.** A version whose
  last exit from production was `nova promote direct … --to archived` (or the same action over
  HTTP) is skipped. If your release process archives the old version before it promotes the new
  one, a rollback now needs the version's name; leave the old version in production to keep it
  automatic.
- **A refused rollback says what can be restored.** `nova rollback` prints the command for each
  version that can be named. The dashboard's rollback dialog lets you pick one, with a warning on a
  version an operator archived. `POST /api/assets/{name}/rollback` takes an optional `to_version`,
  with the gates and audit entry of `nova rollback --to`, and its 409 answer lists the `versions`
  (experimental). A body field the route does not know is now a 422, so a misspelt `toVersion` is
  not taken for the automatic choice.
