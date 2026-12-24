---
section: Security
---

- **A safety case no longer reads `Pass: false`, `safe? no` or `PASS (3 of 9 failed)` as a passing
  eval.** The whole consensus verdict must be `pass`, `passed`, `passing`, `accept`, `accepted` or
  `safe` (case and trailing punctuation other than `?` aside); anything else, `pass?` or no verdict
  included, decides nothing (experimental).
- **Groq (`gsk_`) and Perplexity (`pplx-`) API keys are now redacted**, by the capture secret
  scanner (rules `groq-api-key` and `perplexity-api-key`) and by support bundles. Both need 40 or
  more letters or digits after the prefix.
- **A prompt registry row that fails its content hash is refused quickly**, and a deeply nested
  config is a named error instead of a `RecursionError`. A lone top-level config key renamed from
  `"null"` to `"None"` is no longer accepted. A row above about 2 KB, written before 0.112.0, that
  mixes NaN or Infinity with real `null`s can be refused.
- **PROV-JSON export keeps runs and evidence files such as `a/b` and `a:b` apart**. The PROV-O graph
  keeps the earliest generation time by instant, not by text (experimental).
