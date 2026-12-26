---
section: Added
---

- **Retention reads in the console (experimental, with `nova serve --experimental --console-read`).** `nova
  retention status`, `plan` and `explain` can run on the server, over its capsule directory, with a `read` token.
  They change nothing and take no path. Legal holds, WORM locks and the policy are read completely or the request
  is refused; a ledger that cannot be parsed counts as an active hold and the answer says so. The reasons of a
  preview carry no error text and no server path. `explain` names the retention bindings with `legal_hold: true`
  that cover the run, says when they cannot be read, and reads holds and
  WORM locks in every registry.
