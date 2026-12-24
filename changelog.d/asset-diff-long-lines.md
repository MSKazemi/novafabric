---
section: Fixed
---

- **`nova asset diff` and `nova prompt diff` no longer wrap long lines in the unified diff.** The
  rest of a wrapped line had no `+` or `-`, so the output was not a usable diff. A U+2028 in a
  prompt no longer splits its line.
- `nova eval agent name@latest`, and the asset status check of `nova capture --asset name@latest`,
  say on stderr which version `latest` meant when the `latest` label points at another one.
