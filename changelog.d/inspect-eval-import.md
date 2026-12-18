---
section: Fixed
---

- **Inspect `.eval` import no longer reports a start journal as mapped when a header exists.**
  `_journal/start.json` beside `header.json` is now listed `not-mapped` in the import ledger, since
  only the header is read. New tests pin the ledger's mapping and log versions, per-member digests,
  incomplete runs, errored and unscored samples, superseded members, secret masking in header
  values, archive tampering, size understatement and compression-bomb refusal. The importer is
  still experimental (`docs/inspect-eval-logs.md`).

- **`nova eval import-inspect` passes imported Inspect values through the secret scanner.**
  Every copied string, scorer name and header value is masked with the capsule secret scanner's rule
  pack. Free-text blocks (run configuration such as `task_args` and `model_args`, a sample's `error`,
  `files` and `setup`) are named in `omitted` and not copied; a sample with an `error` is kept visible as
  `errored`; a categorical score value over 64 characters becomes `omitted` instead of a score. A short
  allow-list of structured fields (`revision`, `packages`, `config`, `model_usage`, `role_usage`, `limit`)
  is still copied. Experimental; see `docs/cli-reference.md`. Tests:
  `tests/eval/test_inspect_interop_content.py`.
