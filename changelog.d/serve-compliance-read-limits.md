---
section: Fixed
---

- **A very large capsule file no longer goes into the memory of a shared `nova serve` through its
  report routes** (works today). Energy, ledger, safety case, Annex IV, NIS2, RoPA, NIST AI RMF and
  governance classify now hold each file they load whole to the existing `--max-diff-*` limits. A
  file over one is answered 413, naming the file and the limit. A local server still has no limit
  unless you set one, and the `nova` command line has none.
- **Two `nova serve` lists are bounded and say so** (works today). `GET /api/assets/{name}/{version}`
  returns the newest 500 eval results at most, with `eval_results_total` and
  `eval_results_truncated`. `GET /api/kg/aliases` answers 413 when more than 10,000 aliases match.
- **`nova server` no longer reads a `capsule.yaml` of any size whole** (works today).
  `GET /v0/capsules/{run_id}` answers 413 `capsule_file_too_large` over 16 MiB. A listing paged with
  an old offset cursor shows a run whose manifest is over the index limit as `unreadable`; before, it
  loaded the file, and left the run out when it could not be parsed.
- **A ledger checkpoint cannot name a stream outside its capsule** (works today). Verification reports
  such a checkpoint as `TAMPER` and does not open the file.
