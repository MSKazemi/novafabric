---
section: Fixed
---

- **Docs and help text: statements that no longer matched the code.** `docs/dashboard.md` said several
  features reach the bundled dashboard only at its next rebuild, or were unreleased, after they had
  shipped; it also said the aligned diff still drew every differing pair and that no browser check
  covered a long diff. The API reference now names `require_seal` on the evidence export and cart
  export routes. `nova session export --help` named a `nova evidence export` command that does not
  exist, `nova db upgrade --help` a `nova backup --profile` form without `create`, and
  `nova eval import-inspect --help` did not say that free-text fields are named, not copied. The
  dashboard's generated command list gains `export-evidence --require-seal` (bundled at its next
  rebuild).
