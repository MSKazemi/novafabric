---
section: Changed
---

- **A used port and a failed diff gate are named.** `nova serve` and `nova server start`
  (experimental) check the port before they say that they listen and before they write a token; when
  it is taken they name it, say what to do and exit 3. `nova diff --assert-no-regressions` (works
  today) says on stderr which sections differ when it exits 1. Its `json` output gains
  `assert_no_regressions` with `result`, `failed_on` and `reason`; the key is present only with the
  flag.
